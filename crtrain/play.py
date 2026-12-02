#!/usr/bin/env python3
# play.py (v2) -- der Bot live. crmem streamt den Spielzustand ueber adb, der GameTracker
# baut daraus denselben Zustand wie im Training, das Modell entscheidet, Taps per adb.
#
#   python play.py model                         (DRY_RUN: zeigt nur, was er tun wuerde)
#   python play.py model --live --auto           (spielt, startet Matches, klickt OK)
#   python play.py model --live --auto --record C:\crbot\selbst --retrain-every 10
#        (spielt endlos, speichert jedes Match MIT seinen Entscheidungen, lernt alle 10 Matches,
#         prueft jedes neue Modell und rollt es zurueck, wenn es schlechter gewinnt)
#
# v3 (2026-12-02): misst live die Verzoegerung Tipp -> Einheit im Speicher und die Platzierungs-Abweichung
#   (messung.json, bleibt ueber Neustarts). v3a: crmem-Neustart mitten im Match setzt seine Zeit "t" auf 0
#   zurueck -> play.py rechnet die Zeit fortlaufend weiter (sonst blieb "Abklingzeit" bis zum alten Stand
#   gesperrt und der Bot spielte trotz 10 Elixier nicht mehr). v3b: Matches unter min_match_s ohne
#   Turm-Entscheidung (3 Kronen) werden NICHT gewertet (kein 'Unentschieden' fuer abgebrochene Matches). Ab 5 Messungen bekommt tactics.LEAD den Median -> Abwehr
#   "abfangen" und Zauber mit Vorhalt. Endbildschirm: nach dem OK-Tippen wird geprueft, ob er weg ist.
#
# Selbst-Lernen braucht Ausprobieren: standardmaessig entscheidet er zufaellig nach seinen
# Wahrscheinlichkeiten (+ --explore Anteil komplett zufaelliger Zellen). --greedy = immer das Beste.
import os, sys, json, time, argparse, subprocess, csv, shutil, threading, queue
import numpy as np

from features import featurize, slot_info, placement_mask, cell_center, FEAT_DIM
from tracker import GameTracker, player_hand, persp, card_cost, card_role
from model import Policy
import tactics
import tuning
from cards import CARDS, register_all

HERE = os.path.dirname(os.path.abspath(__file__))
CFG = {
    "adb": r"C:\platform-tools\adb.exe",
    "crmem": "/data/local/tmp/crmem2",
    "pkg": "com.supercell.clashroyale",
    "tick_ms": 200,
    "status_every_s": 3.0,
    "freeze_s": 10.0,            # so lange nichts veraendert = Match-Ende (Endbildschirm)
    "min_match_s": 90.0,         # vorher gilt Stillstand NICHT als Ende
    "silence_restart_s": 30.0,   # crmem hat schon Zeilen geschickt, dann kommt so lange keine mehr -> neu starten
    "startup_silence_s": 120.0,  # Start: crmem scannt erst den ganzen Speicher, bevor die erste Zeile kommt
    "max_silent_restarts": 3,    # so viele Neustarts hintereinander OHNE jede Zeile, dann aufgeben statt endlos neu starten
    "rescan_quiet_s": 30.0,      # so lange nach einer crmem-Neusuche zaehlt Stillstand NICHT als Ende
    "img_check_s": 5.0,          # Abstand der Endbildschirm-Pruefungen (Screenshot)
    "freeze_blind_s": 45.0,      # ohne Bilderkennung: so lange muss alles stillstehen
    "probe_cell": (0.04, 0.5),   # Erkennungs-Zug: hinten Mitte, eigene Seite
    "cooldown_s": 1.0,           # Mindestabstand zwischen zwei Zuegen (zusaetzlich: warten bis der letzte angekommen ist)
    "card_slots_px": [(330, 1760), (530, 1760), (730, 1760), (930, 1760)],
    "arena_px": {"x0": 70, "x1": 1010, "y_top": 180, "y_bot": 1560},
}


# ---------------- Kalibrierung / Menue ----------------
def load_calib():
    cal = None
    for p in (os.path.join(HERE, "calib.json"), os.path.join(os.path.dirname(HERE), "calib.json")):
        try:
            cal = json.load(open(p, encoding="utf-8"))
            break
        except Exception:
            pass
    if cal is None:
        return False
    if not os.path.exists(os.path.join(HERE, "calib.json")):
        try:
            shutil.copy(p, os.path.join(HERE, "calib.json"))
            print("Kalibrierung aus der Sicherung C:\\crbot\\calib.json wiederhergestellt")
        except Exception:
            pass
    for k in ("card_slots_px", "arena_px", "start_sequence", "end_sequence"):
        if k in cal:
            CFG[k] = cal[k]
    CFG["_calib_keys"] = list(cal.keys())
    return True


def kill_crmem():
    """Alle crmem2-Prozesse auf dem Handy beenden. 'pkill -x' trifft nur den Prozessnamen 'crmem2'.
    Das fruehere 'pkill -f crmem2' traf JEDEN Prozess, in dessen Kommandozeile 'crmem2' vorkommt:
    auch die su/sh-Huellen, auch von Hand gestartete Instanzen, auch den eigenen adb-Aufruf."""
    try:
        subprocess.run([CFG["adb"], "shell", "su -c 'pkill -x crmem2'"], capture_output=True,
                       stdin=subprocess.DEVNULL, timeout=20)
    except Exception:
        pass


LOCK = os.path.join(HERE, "play.lock")


def _pid_alive(pid):
    """True, wenn ein Prozess mit dieser PID laeuft. tasklist-Ausgabe als Bytes lesen:
    deutsches Windows schreibt in der OEM-Codepage (cp850, 'ausgefuehrt' = 0x81),
    text=True (cp1252) warf dabei im Reader-Thread UnicodeDecodeError."""
    try:
        out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
                             capture_output=True, timeout=10).stdout or b""
    except Exception:
        return False
    return f'"{pid}"'.encode("ascii") in out          # exaktes CSV-Feld, kein Teilstring-Treffer


def take_lock():
    """None = Sperre genommen; sonst die PID des anderen laufenden play.py"""
    try:
        old = int(open(LOCK).read().strip())
    except Exception:
        old = None
    if old and old != os.getpid() and _pid_alive(old):
        return old
    try:
        open(LOCK, "w").write(str(os.getpid()))
    except Exception:
        pass
    return None


def release_lock():
    try:
        if int(open(LOCK).read().strip()) == os.getpid():
            os.remove(LOCK)
    except Exception:
        pass


def adb_tap(x, y):
    subprocess.run([CFG["adb"], "shell", "input", "tap", str(int(x)), str(int(y))], capture_output=True)


def clean_seq(seq):
    out = []
    for x, y, w in seq or []:
        if out and abs(x - out[-1][0]) < 40 and abs(y - out[-1][1]) < 40:
            continue
        out.append([x, y, w])
    return out


def run_seq(name, live):
    seq = clean_seq(CFG.get(name))
    if not seq:
        print(f"  [auto] keine '{name}' kalibriert -- python calibrate.py button ok / kaempfen")
        return
    for x, y, wait in seq:
        time.sleep(max(0.0, float(wait)))
        if live:
            adb_tap(x, y)
        print(f"  [auto] {name}: tippe ({x}, {y}){'' if live else '  (DRY_RUN)'}")


def menu_action(kind, live):
    import buttons
    name = "ok" if kind == "end" else "kaempfen"
    if buttons.cv2 is not None and buttons.have(name):
        hits = 0
        while hits < (4 if kind == "end" else 1):
            if not buttons.tap_button(CFG["adb"], name, adb_tap, timeout=20 if hits == 0 else 5, live=live):
                break
            hits += 1
            time.sleep(1.5)
        if hits:
            if kind == "end":
                _end_gone_check(live)
            return
        print(f"  [bild] '{name}' nicht gefunden -- nehme die aufgenommene Tipp-Folge")
    run_seq("end_sequence" if kind == "end" else "start_sequence", live)
    if kind == "end":
        _end_gone_check(live)


def _end_gone_check(live, tries=3):
    """v3: nach dem OK-Tippen pruefen, ob der Endbildschirm wirklich weg ist; sonst nochmal tippen"""
    if not live:
        return
    import buttons
    for i in range(tries):
        time.sleep(2.0)
        seen = end_screen_seen()
        if seen is None or not seen:
            return                                   # weg (oder nicht pruefbar)
        print(f"  [bild] Endbildschirm noch da -> 'ok' nochmal ({i + 1}/{tries})")
        if not buttons.tap_button(CFG["adb"], "ok", adb_tap, timeout=5, live=live):
            run_seq("end_sequence", live)
    print("  [bild] Endbildschirm nach mehreren Versuchen noch da -- Kalibrierung 'ok' pruefen (python calibrate.py button ok)")


def end_screen_seen():
    """True = 'ok'-Button sichtbar (Endbildschirm), False = nicht sichtbar,
    None = nicht pruefbar (kein OpenCV, keine Vorlage 'ok' oder Screenshot fehlgeschlagen)"""
    import buttons
    if buttons.cv2 is None or not buttons.have("ok"):
        return None
    img = buttons.screenshot(CFG["adb"])
    if img is None:
        return None
    hit = buttons.find(img, "ok")
    return bool(hit and hit[2] >= buttons.THRESH)


def stillstand_is_end(now, last_change, last_rescan, last_check, seen_fn):
    """Daten stehen still -- ist das wirklich das Match-Ende?
    Nicht waehrend/kurz nach einer crmem-Neusuche (alte Objekte liefern eingefrorene Werte).
    Mit Bilderkennung: nur wenn der 'ok'-Button zu sehen ist. Ohne: erst nach freeze_blind_s.
    -> (ist_ende, neuer_zeitpunkt_der_letzten_pruefung)"""
    if now - last_rescan < CFG["rescan_quiet_s"] or now - last_check < CFG["img_check_s"]:
        return False, last_check
    seen = seen_fn()
    if seen is None:
        return now - last_change > CFG["freeze_blind_s"], now
    return seen, now


def opp_elx_txt(tr, own):
    """Gegner-Elixier fuer die Anzeige: nur der gelesene Wert, sonst 'unbekannt' (keine Schaetzung)"""
    return f"{tr.elx(1 - own):.1f}" if tr.elx_known(1 - own) else "unbekannt"


def to_screen(y, x):
    a = CFG["arena_px"]
    return a["x0"] + x * (a["x1"] - a["x0"]), a["y_bot"] - y * (a["y_bot"] - a["y_top"])


# ---------------- Aufnahme / Lernen / Bewertung ----------------
class Recorder:
    def __init__(self, folder):
        self.folder, self.f, self.n = folder, None, 0
        os.makedirs(folder, exist_ok=True)

    def tick(self, tk):
        if self.f is None:
            name = time.strftime("self_%Y%m%d_%H%M%S.jsonl")
            self.f = open(os.path.join(self.folder, name), "w", encoding="utf-8")
            print(f"[aufnahme] -> {name}")
        self.f.write(json.dumps(tk) + "\n")

    def close(self):
        if self.f:
            self.f.close(); self.f = None; self.n += 1


RESULTS = os.path.join(HERE, "ergebnisse.csv")
MESS = os.path.join(HERE, "messung.json")
LAT_MIN, LAT_MAX, LAT_N = 0.05, 3.0, 5        # gueltiger Bereich (s) und Mindestanzahl fuer tactics.LEAD


def load_mess():
    try:
        d = json.load(open(MESS, encoding="utf-8"))
        return {"lat": [float(v) for v in d.get("lat", [])][-60:],
                "err_y": [float(v) for v in d.get("err_y", [])][-60:],
                "err_x": [float(v) for v in d.get("err_x", [])][-60:]}
    except Exception:
        return {"lat": [], "err_y": [], "err_x": []}


def save_mess(ms):
    try:
        json.dump({k: v[-60:] for k, v in ms.items()}, open(MESS, "w", encoding="utf-8"))
    except Exception:
        pass


def lead_from(ms):
    """Median der gemessenen Verzoegerung, oder 0 (aus), solange zu wenig gemessen"""
    v = ms["lat"]
    return float(np.median(v)) if len(v) >= LAT_N else 0.0


def log_result(model_id, res, crowns, phi, plays):
    new = not os.path.exists(RESULTS)
    with open(RESULTS, "a", newline="", encoding="utf-8") as f:
        w = csv.writer(f, delimiter=";")
        if new:
            w.writerow(["zeit", "modell", "ergebnis", "kronen_wir", "kronen_gegner", "bilanz", "zuege"])
        w.writerow([time.strftime("%Y-%m-%d %H:%M:%S"), model_id, res, crowns[0], crowns[1], f"{phi:.1f}", plays])


def win_rate(model_id, last=20):
    if not os.path.exists(RESULTS):
        return None, 0
    rows = [r for r in csv.DictReader(open(RESULTS, encoding="utf-8"), delimiter=";") if r["modell"] == model_id]
    rows = rows[-last:]
    if not rows:
        return None, 0
    wins = sum(1 for r in rows if r["ergebnis"] == "1")
    return wins / len(rows), len(rows)


def retrain(args):
    py = sys.executable
    logs = [args.data, os.path.join(args.record, "*.jsonl")]
    out = os.path.join(HERE, "auto")
    target = os.path.abspath(args.model)
    print("[lernen] messe Kartenwerte (Tempo, Reichweite, Schaden) ...")
    if subprocess.run([py, os.path.join(HERE, "kartenwerte.py"), *logs, "-o", os.path.join(HERE, "kartenwerte.json")]).returncode:
        print("[lernen] Kartenwerte fehlgeschlagen -- Simulator bleibt beim alten Stand")
    print("[lernen] baue Datensatz aus eigenen Matches + Replays ...")
    extra = ["--nur-selbst"] if args.nur_selbst else []
    if subprocess.run([py, os.path.join(HERE, "build_dataset.py"), *logs, "-o", out + "_ds", *extra]).returncode:
        print("[lernen] Datensatz fehlgeschlagen -- behalte altes Modell"); return None
    if subprocess.run([py, os.path.join(HERE, "train_bc.py"), out + "_ds", "-o", target, "--epochs", "25"]).returncode:
        print("[lernen] Training fehlgeschlagen -- behalte altes Modell"); return None
    print(f"[lernen] weitertrainiert und geladen: {target}")
    return Policy(target)


def start_model(path, data_glob):
    """ungelerntes Start-Modell fuers reine Selbstspiel: zufaelliges Netz, nur die Positions-Normierung
    (das 'Lineal') kommt aus vorhandenen Aufnahmen. Gespielt wird anfangs von den Profi-Regeln."""
    import glob as _g
    from build_dataset import load_ticks, split_episodes, learn_norms, usable
    from model import Net
    from features import FEAT_DIM, N_CELLS, X_BINS, Y_BINS, FEATURE_VERSION
    paths = sorted(_g.glob(data_glob))
    eps = [e for e in split_episodes(load_ticks(paths)) if usable(e)] if paths else []
    if not eps:
        sys.exit("NUR SELBSTSPIEL braucht fuer die Positions-Normierung mind. 1 Aufnahme in " + data_glob)
    norms = learn_norms(eps)
    if os.path.exists(path + ".npz"):
        vdir = os.path.join(os.path.dirname(os.path.abspath(path)), "modelle"); os.makedirs(vdir, exist_ok=True)
        stamp = os.path.basename(path) + time.strftime("_replay_%Y%m%d_%H%M%S")
        for ext in (".npz", "_meta.json"):
            if os.path.exists(path + ext):
                shutil.copy(path + ext, os.path.join(vdir, stamp + ext))
        print(f"[nur selbst] altes Replay-Modell gesichert: modelle/{stamp}")
    net = Net([], seed=int(time.time()) % 1000)
    meta = {"feat_dim": FEAT_DIM, "n_cells": N_CELLS, "x_bins": X_BINS, "y_bins": Y_BINS, "norms": norms,
            "extra_cards": {}, "feature_version": FEATURE_VERSION, "play_logit_shift": -5.0,
            "n_spell_cells": 0, "n_own_matches": 0, "untrained": True, "nur_selbst": True,
            "trained": time.strftime("start_%Y-%m-%d %H:%M:%S")}
    net.save(path, meta)
    print(f"[nur selbst] ungelerntes Start-Modell angelegt ({len(norms)} Positions-Layouts aus {len(eps)} Aufnahme(n)) "
          f"-> spielt anfangs nach Profi-Regeln + Ausprobieren")


def latest_backup(model_path):
    vdir = os.path.join(os.path.dirname(os.path.abspath(model_path)), "modelle")
    base = os.path.basename(model_path)
    if not os.path.isdir(vdir):
        return None
    c = sorted(f for f in os.listdir(vdir) if f.startswith(base + "_") and f.endswith(".npz") and "_meta" not in f)
    return os.path.join(vdir, c[-1][:-4]) if c else None


# ---------------- Entscheidung ----------------
def spell_cell(tr, own, cm):
    """Startwert fuer Zauber, solange er ihr Ziel noch nicht gelernt hat: dort, wo am meisten
    gegnerischer Wert steht (Einheiten), sonst der schwaechere gegnerische Prinzessinnenturm"""
    from features import cell_of, X_BINS
    score = np.zeros(cm.shape[0])
    for u in tr.units.values():
        yx = tr.yx_of(u, own)
        if u.owner == 1 - own and yx is not None:
            score[cell_of(*yx)] += u.value * max(0.0, u.hp / u.mh if u.mh else 0)
    if score.max() > 0:
        # Nachbarzellen mitzaehlen (Zauber treffen eine Flaeche)
        g = score.reshape(-1, X_BINS)
        s2 = g.copy()
        s2[1:] += g[:-1]; s2[:-1] += g[1:]; s2[:, 1:] += g[:, :-1]; s2[:, :-1] += g[:, 1:]
        s2 = s2.reshape(-1)
        s2[~cm] = -1
        return int(np.argmax(s2))
    tw = tr.towers_of(1 - own)
    left = tr.tower_frac(tw.get("L")) <= tr.tower_frac(tw.get("R"))   # v4h: L/R = Bildschirm-Seite
    return cell_of(0.84, 0.25 if left else 0.75)


def canon(tk, src, own):
    """Tick so umsortieren, dass unser Spieler immer an Stelle `own` steht (crmem kann die Reihenfolge
    nach einer Neusuche aendern oder nur noch 1 Objekt liefern)"""
    out = dict(tk)
    for key in ("elx", "hands"):
        lst = tk.get(key)
        if not lst:
            continue
        c = [None, None]
        if 0 <= src < len(lst):
            c[own] = lst[src]
        if 0 <= 1 - src < len(lst):
            c[1 - own] = lst[1 - src]
        out[key] = c
    out["own"] = own
    return out


def sample(probs, legal, greedy, eps, rng):
    p = np.where(legal, probs, 0.0)
    if p.sum() <= 0:
        return None
    if greedy:
        return int(np.argmax(p))
    if eps > 0 and rng.random() < eps:
        idx = np.where(legal)[0]
        return int(rng.choice(idx))
    p = p / p.sum()
    return int(rng.choice(len(p), p=p))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("model")
    ap.add_argument("--live", action="store_true")
    ap.add_argument("--auto", action="store_true")
    ap.add_argument("--from-file")
    ap.add_argument("--own", type=int, default=-1)
    ap.add_argument("--record", metavar="ORDNER")
    ap.add_argument("--retrain-every", type=int, default=0)
    ap.add_argument("--data", default=r"C:\crbot\crbot_data\*.jsonl")
    ap.add_argument("--greedy", action="store_true", help="immer die beste Option (kein Ausprobieren)")
    ap.add_argument("--explore", type=float, default=None,
                    help="Anteil komplett zufaelliger Platzierungen (Standard: 10 %%, sinkt mit Erfahrung auf 3 %%)")
    ap.add_argument("--seed", type=int, default=None)
    ap.add_argument("--nur-selbst", action="store_true",
                    help="nur durch eigenes Spielen lernen (startet ohne Replay-Wissen, Replays nur als Lineal)")
    args = ap.parse_args()
    rng = np.random.default_rng(args.seed)

    if load_calib():
        miss = [k for k in ("card_slots_px", "arena_px") if k not in CFG.get("_calib_keys", [])]
        print("Kalibrierung aus calib.json geladen")
        if miss:
            print(f"WARNUNG: {', '.join(miss)} NICHT kalibriert -> python calibrate.py match")
    else:
        print("WARNUNG: keine calib.json -- python calibrate.py match")
    if args.nur_selbst:
        need = not os.path.exists(args.model + ".npz")
        if not need:
            try:
                need = not json.load(open(args.model + "_meta.json")).get("nur_selbst") and \
                    not json.load(open(args.model + "_meta.json")).get("untrained")
            except Exception:
                need = True
        if need:
            start_model(args.model, args.data)
    try:
        pol = Policy(args.model)
    except FileNotFoundError:
        sys.exit(f"Kein Modell '{args.model}.npz'. Erst trainieren (trainieren.bat).")
    except ValueError:
        sys.exit(f"Modell '{args.model}' ist eine alte Version -- bitte neu trainieren (trainieren.bat).")
    register_all(pol.meta.get("extra_cards"))
    model_id = pol.meta.get("trained", "?")
    shift = float(pol.meta.get("play_logit_shift", -2.0))
    rec = Recorder(args.record) if args.record else None

    def explore_rate(p):
        if args.explore is not None:
            return args.explore
        return max(0.03, 0.10 * (1.0 - p.meta.get("n_own_matches", 0) / 300.0))
    explore = explore_rate(pol)

    def load_kw():
        try:
            tactics.KW = json.load(open(os.path.join(HERE, "kartenwerte.json"), encoding="utf-8"))
        except Exception:
            tactics.KW = None
        kw = tactics.KW
        n = sum(1 for e in (kw or {}).get("cards", {}).values() if all(k in e for k in ("speed", "range", "dps")))
        on = kw is not None and pol.meta.get("n_sim", 0) >= 30 and pol.meta.get("sim_r", 0) >= 0.1
        print(f"[simulator] {n} Karten gemessen, Pruefung r={pol.meta.get('sim_r', 0):+.2f} "
              f"(n={pol.meta.get('n_sim', 0)}) -> {'AN' if on else 'aus (noch zu wenig Daten/zu ungenau)'}")
    load_kw()
    MS = load_mess()
    tactics.LEAD = lead_from(MS)
    print(f"[messung] Tipp->Einheit: {len(MS['lat'])} Messungen"
          + (f", Median {tactics.LEAD:.2f} s -> Vorhalt AN" if tactics.LEAD > 0 else f" -> Vorhalt aus (ab {LAT_N} Messungen)"))
    TUNE = tuning.load()
    print(f"[abstimmung] Regel-Werte: " + ", ".join(f"{k}={v:.2f}" for k, v in TUNE["mean"].items()))

    RESCAN = [0.0]                            # Zeitpunkt der letzten Neusuche in crmem
    RESTART = [False]                         # crmem collect neu starten (alte Objekte)
    IMG = [0.0]                               # Zeitpunkt der letzten Endbildschirm-Pruefung
    if args.from_file:
        proc, stream, args.live = None, open(args.from_file, encoding="utf-8"), False
    else:
        cmd = f"su -c '{CFG['crmem']} {CFG['pkg']} collect - 0 {CFG['tick_ms']}; echo \"[crmem-exit] rc=$?\" >&2'"
        PROC = [None]
        QUE = [None]
        ST = [None]

        def start_collect():
            p = subprocess.Popen([CFG["adb"], "shell", cmd], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                 stdin=subprocess.DEVNULL, text=True, bufsize=1, errors="replace")
            q = queue.Queue()
            st = {"first": False, "t0": time.time()}   # kam von DIESEM crmem schon eine Zeile? / Startzeit

            def pipe_out(pp=p, qq=q, st=st):
                # stdout in einem eigenen Thread lesen: so blockiert die Hauptschleife nie auf readline()
                for ln in pp.stdout:
                    st["first"] = True
                    qq.put(ln)
                qq.put(None)                     # Stream zu Ende

            def pipe_err(pp=p, st=st):
                for ln in pp.stderr:
                    if not st["first"] and ln.strip():
                        print("[crmem-start] " + ln.strip())      # solange noch nichts kam: alles zeigen
                        if "neu gesucht" in ln:
                            RESCAN[0] = time.time()
                        continue
                    if any(k in ln for k in ("Spieler", "Player-Objekte", "neu gesucht", "Regionen", "[pos]", "nicht gefunden", "FEHLER",
                                             "Wartungsblock", "veraendert/verschwunden", "crmem-exit", "Segmentation", "Terminated")):
                        print("[crmem] " + ln.strip())
                    if "neu gesucht" in ln:
                        RESCAN[0] = time.time()
            threading.Thread(target=pipe_out, daemon=True).start()
            threading.Thread(target=pipe_err, daemon=True).start()
            PROC[0] = p
            QUE[0] = q
            ST[0] = st
            return p

        def restart_collect(why):
            p = PROC[0]
            try:
                p.terminate()
            except Exception:
                pass
            kill_crmem()
            time.sleep(1.0)                      # dem Handy Zeit lassen, den Prozess wirklich zu beenden
            print(f"[crmem] neu gestartet ({why}) -> sucht frisch")
            start_collect()
            RESCAN[0] = time.time()

        def collect_lines():
            last_line = time.time()
            eof_fails = 0
            silent_restarts = 0
            while True:
                if RESTART[0]:
                    RESTART[0] = False
                    restart_collect("alte Spieler-Objekte")
                    last_line = time.time()
                    continue
                try:
                    ln = QUE[0].get(timeout=1.0)
                except queue.Empty:
                    started = ST[0]["first"]
                    limit = CFG["silence_restart_s"] if started else CFG["startup_silence_s"]
                    quiet = time.time() - last_line
                    bucket = int(quiet // 15)
                    if bucket == 0:
                        ST[0]["hb"] = 0
                    elif bucket != ST[0].get("hb"):
                        ST[0]["hb"] = bucket                  # Lebenszeichen alle 15 s, damit "haengt" sichtbar wird
                        print(f"[crmem] {'sucht noch' if not started else 'schweigt'} seit {quiet:.0f} s, "
                              f"keine Zeile auf stdout (Neustart nach {limit:.0f} s)")
                    if quiet > limit:
                        if not started:
                            silent_restarts += 1
                            if silent_restarts >= CFG["max_silent_restarts"]:
                                print(f"[crmem] {silent_restarts}x gestartet, aber nie eine Zeile bekommen -> gebe auf. "
                                      "Pruefen: Spiel offen? crmem2 auf dem Handy (adb push)? "
                                      "Von Hand: adb shell su -c \"/data/local/tmp/crmem2 com.supercell.clashroyale players\"")
                                break
                        restart_collect(f"{limit:.0f} s keine Zeile")
                        last_line = time.time()
                    continue
                if ln is None:                   # Stream zu Ende (crmem beendet / adb weg)
                    eof_fails += 1
                    try:
                        rc = PROC[0].wait(timeout=3)
                    except Exception:
                        rc = None
                    print(f"[crmem] Stream zu Ende nach {time.time() - ST[0]['t0']:.1f} s, "
                          f"adb-Exitcode {rc} (su meldet Signal-Tode oft als 0 -> massgeblich ist die Zeile [crmem-exit] rc=N: "
                          f"143 = SIGTERM, 139 = Absturz, 130 = SIGINT, 0 = normal beendet)")
                    if eof_fails > 5:
                        break
                    time.sleep(3.0)
                    restart_collect(f"Stream beendet, Versuch {eof_fails}")
                    last_line = time.time()
                    continue
                eof_fails = 0
                silent_restarts = 0
                last_line = time.time()
                yield ln
        other = take_lock()
        if other:
            sys.exit(f"Es laeuft schon ein play.py (PID {other}). Zwei Boete toeten sich gegenseitig das crmem2 "
                     f"auf dem Handy. Erst das andere Fenster mit Strg+C beenden.")
        kill_crmem()                              # Waisen vom letzten Lauf (Strg+C beendet nur den adb-Client)
        time.sleep(1.0)
        start_collect()
        proc = PROC[0]
        stream = collect_lines()
    mode = "LIVE" if args.live else "DRY_RUN"
    print(f"Bot laeuft ({mode}, {'immer das Beste' if args.greedy else f'lernend: zufaellig nach Bewertung, {explore:.0%} Erkunden'}). "
          f"Zugbewerter r={pol.meta.get('q_adv_r', 0):+.2f} (n={pol.meta.get('n_q', 0)}). Strg+C stoppt.")


    def flip_src(why):
        M["src"] = 1 - M["src"]
        M["own_deck"] = set()
        print(f"[pruefung] crmem-Spieler-Reihenfolge geaendert ({why}) -> eigene Daten jetzt aus Objekt {M['src']}")

    # Match-Zustand
    def new_match():
        tactics.P = tuning.sample(TUNE, rng, explore=not args.greedy)
        return {"tr": GameTracker(pol.meta["norms"]), "own": args.own,
                "probe": None, "last_probe": 0.0, "fails": 0, "last_play": -99.0, "last_try": None,
                "y_shift": 0.0, "plays": 0, "start": time.time(), "slot_votes": {},
                "x_pairs": [], "pending_x": [], "dir_probe": 0.0,
                "ticks": [], "taps": [], "ev_seen": 0, "foreign": 0, "elx_chg": [0, 0], "elx_last": [None, None],
                "own_deck": set(), "miss": 0, "pause_until": 0.0, "rescan_seen": RESCAN[0], "src": args.own}
    M = new_match()
    KNOWN_DECK = set()                        # eigenes Deck aus gewerteten Matches (bleibt ueber Matches)
    slot_map = list(range(4))                 # Speicher-Slot -> Bildschirm-Slot (wird geprueft)
    x_flip = False                            # Bildschirm links/rechts gespiegelt? (wird geprueft)
    was_match, empty_since, last_sig, last_change, last_menu = False, None, None, time.time(), 0.0
    last_status = -99.0
    post_end = False
    matches = 0
    since_train = 0
    prev_model_id, eval_after = None, 0

    def refresh_norms(Mx):
        try:
            from build_dataset import learn_norms
            nn = dict(pol.meta["norms"])
            nn.update(learn_norms([Mx["ticks"]]))
            Mx["tr"].norms = nn
        except Exception as ex:
            print(f"  (Lineal-Update uebersprungen: {ex})")

    def replay_result(Mx):
        """Match nach dem Ende noch einmal komplett durchrechnen (wie im Training) -> verlaesslichere
        Turm-Zuordnung als live"""
        try:
            from build_dataset import learn_norms
            nn = dict(pol.meta["norms"]); nn.update(learn_norms([Mx["ticks"]]))
            t2 = GameTracker(nn)
            t2.own = Mx["own"]                     # eigener Spieler wie im Bot (nicht crmems 'own'-Feld)
            for x in Mx["ticks"]:
                if Mx["own"] is not None and Mx["own"] >= 0:
                    x = dict(x); x["own"] = Mx["own"]
                t2.update(x)
            t2.finalize()
            return t2 if t2.tower_side else None
        except Exception:
            return None

    def finish_match(reason):
        nonlocal M, matches, since_train, pol, model_id, shift, prev_model_id, eval_after, explore
        tr, own = M["tr"], M["own"]
        if own is not None and own >= 0 and tr.n > 50 and M["plays"] >= 3 and len(tr.deck.get(own) or []) >= 6:
            KNOWN_DECK.clear(); KNOWN_DECK.update(tr.deck[own])   # Deck dieses Matches merken (fuer die Fremd-Hand-Pruefung)
        dur = time.time() - M["start"]
        if own is not None and own >= 0 and tr.n > 50 and dur < CFG["min_match_s"] \
                and max(tr.crowns(own), tr.crowns(1 - own)) < 3:
            print(f"[ergebnis] NICHT gewertet: Match nur {dur:.0f} s (unter {CFG['min_match_s']:.0f} s) ohne Entscheidung "
                  f"-> abgebrochen oder falsches Ende, kein Eintrag in ergebnisse.csv")
        elif own is not None and own >= 0 and tr.n > 50:
            t2 = replay_result(M)
            if t2 is not None:
                if (t2.crowns(own), t2.crowns(1 - own)) != (tr.crowns(own), tr.crowns(1 - own)):
                    print(f"[ergebnis] live gezaehlt {tr.crowns(own)}:{tr.crowns(1 - own)}, nachgerechnet "
                          f"{t2.crowns(own)}:{t2.crowns(1 - own)} -> nehme nachgerechnet")
                tr = t2
            tr.finalize()
            bonus, res = tr.outcome(own)
            log_result(model_id, res, (tr.crowns(own), tr.crowns(1 - own)), tr.phi(own), M["plays"])
            if M["plays"] > 0:
                for ch_ in tuning.record(TUNE, tactics.P, res, tr.phi(own)):
                    print(f"[abstimmung] {ch_}")
            print(f"[ergebnis] {'Sieg' if res > 0 else 'Niederlage' if res < 0 else 'Unentschieden'}  "
                  f"Kronen {tr.crowns(own)}:{tr.crowns(1 - own)}  Zuege {M['plays']}")
        else:
            print(f"[ergebnis] NICHT gewertet: eigener Spieler {own}, Ticks {tr.n} (noetig: eigener Spieler bekannt "
                  f"und mehr als 50 Ticks) -> kein Eintrag in ergebnisse.csv, keine Abstimmung")
        ml, my, mx = M.get("lat_m", []), M.get("err_m_y", []), M.get("err_m_x", [])
        if ml or my:
            MS["lat"] += ml; MS["err_y"] += my; MS["err_x"] += mx
            save_mess(MS)
            tactics.LEAD = lead_from(MS)
            print(f"[messung] dieses Match: Tipp->Einheit "
                  f"{('%.2f s (n=%d)' % (np.median(ml), len(ml))) if ml else '-'}, Platzierung daneben "
                  f"{('y %.3f / x %.3f (n=%d)' % (np.median(np.abs(my)), np.median(np.abs(mx)), len(my))) if my else '-'}"
                  f"  -> Vorhalt {('%.2f s' % tactics.LEAD) if tactics.LEAD > 0 else 'aus'}")
        matches += 1
        print(f"[auto] Match {matches} vorbei ({reason}) -> Ende wegklicken")
        menu_action("end", args.live)
        if rec:
            rec.close()
            since_train += 1
            # neues Modell schlechter als das vorige? -> zurueckrollen
            if prev_model_id and eval_after and since_train >= eval_after:
                wr_new, n_new = win_rate(model_id)
                wr_old, n_old = win_rate(prev_model_id)
                if wr_new is not None and wr_old is not None and n_new >= 8 and wr_new < wr_old - 0.20:
                    bk = latest_backup(args.model)
                    if bk:
                        for ext in (".npz", "_meta.json"):
                            shutil.copy(bk + ext, os.path.abspath(args.model) + ext)
                        pol = Policy(args.model); model_id = pol.meta.get("trained", "?")
                        shift = float(pol.meta.get("play_logit_shift", -2.0))
                        print(f"[bewertung] neues Modell gewinnt {wr_new:.0%} statt {wr_old:.0%} -> zurueckgerollt")
                eval_after = 0
            if args.retrain_every and since_train >= args.retrain_every:
                newpol = retrain(args)
                if newpol is not None:
                    prev_model_id = model_id
                    pol = newpol; model_id = pol.meta.get("trained", "?")
                    shift = float(pol.meta.get("play_logit_shift", -2.0))
                    explore = explore_rate(pol)
                    load_kw()
                    print(f"[lernen] Zugbewerter r={pol.meta.get('q_adv_r', 0):+.2f}, Erkunden jetzt {explore:.0%}")
                    eval_after = 10
                since_train = 0
        M = new_match()

    T_OFF, T_LAST = [0], [None]               # v3a: Zeit-Versatz nach crmem-Neustart (crmem zaehlt t ab seinem Start)
    try:
        n_junk = 0
        for line in stream:
            if not line.startswith("{"):
                n_junk += 1                              # bisher still verworfen -> sah aus wie "haengt"
                if n_junk <= 5 or n_junk % 100 == 0:
                    print(f"[crmem-stdout] keine JSON-Zeile #{n_junk}: {line.strip()[:160]!r}")
                continue
            try:
                tk = json.loads(line)
            except ValueError:
                n_junk += 1
                if n_junk <= 5 or n_junk % 100 == 0:
                    print(f"[crmem-stdout] kaputte JSON-Zeile #{n_junk}: {line.strip()[:160]!r}")
                continue
            if isinstance(tk.get("t"), (int, float)):
                if T_LAST[0] is not None and tk["t"] + T_OFF[0] < T_LAST[0] - 500:
                    T_OFF[0] = T_LAST[0] - tk["t"] + CFG["tick_ms"]
                    print(f"[zeit] crmem-Zeit sprang zurueck (Neustart) -> wird fortlaufend weitergezaehlt "
                          f"(Versatz {T_OFF[0] / 1000:.1f} s)")
                tk["t"] = tk["t"] + T_OFF[0]
                T_LAST[0] = tk["t"]
            wall = time.time()
            # ---------- Menue / Match-Ende ----------
            if not tk.get("ents"):
                post_end = False
                if args.auto:
                    empty_since = empty_since or wall
                    if wall - empty_since > 3 and wall - last_menu > 12:
                        if was_match:
                            was_match = False
                            finish_match("Einheiten weg")
                        else:
                            print("[auto] Menue -> Match starten")
                            menu_action("start", args.live)
                            M = new_match()
                        last_menu = time.time()
                continue
            empty_since = None
            if args.auto:
                sig = (tuple(tk.get("elx") or []), tuple((e["b"], e["hp"]) for e in tk["ents"]))
                if post_end:
                    if sig == last_sig:
                        continue                         # noch der alte Endbildschirm
                    post_end = False
                if sig == last_sig and was_match and wall - last_change > CFG["freeze_s"] \
                        and wall - M.get("diag_t", 0.0) >= 15.0:
                    why = []
                    if wall - M["start"] <= CFG["min_match_s"]:
                        why.append(f"Match erst {wall - M['start']:.0f} s alt (min_match_s={CFG['min_match_s']:.0f})")
                    if wall - last_menu <= 12:
                        why.append("letzte Menue-Aktion vor weniger als 12 s")
                    if not args.from_file and wall - RESCAN[0] < CFG["rescan_quiet_s"]:
                        why.append(f"crmem-Neusuche/Neustart vor {wall - RESCAN[0]:.0f} s (Ruhe {CFG['rescan_quiet_s']:.0f} s)")
                    if not why:
                        why.append("Endbildschirm ('ok'-Button) nicht erkannt oder nicht pruefbar")
                    M["diag_t"] = wall
                    print(f"[auto] Daten stehen seit {wall - last_change:.0f} s still, Match-Ende noch nicht erkannt: "
                          + "; ".join(why))
                if sig != last_sig:
                    last_sig, last_change = sig, wall
                    was_match = True
                elif (wall - last_change > CFG["freeze_s"] and wall - M["start"] > CFG["min_match_s"]
                      and wall - last_menu > 12 and was_match):
                    if args.from_file:
                        is_end = True                        # Offline-Replay: kein Handy, keine Neusuche
                    else:
                        is_end, IMG[0] = stillstand_is_end(wall, last_change, RESCAN[0], IMG[0], end_screen_seen)
                        if not is_end and wall - IMG[0] < 0.5:
                            print("[auto] Stillstand, aber kein Endbildschirm / Neusuche kuerzlich -> Match laeuft weiter")
                    if is_end:
                        was_match = False
                        post_end = True
                        finish_match("Stillstand")
                        last_menu = time.time()
                        continue
            tr = M["tr"]
            if M["own"] is not None and M["own"] >= 0 and M["src"] != M["own"]:
                tk = canon(tk, M["src"], M["own"])      # crmem-Reihenfolge -> feste Reihenfolge dieses Matches
            tr.update(tk)
            M["ticks"].append(tk)
            if len(M["ticks"]) in (100, 300, 600):
                refresh_norms(M)                          # Positions-Lineal an dieses Match anpassen
            if len(M["ticks"]) == 60 and tr.own_tower_mh and tr.tower_mh:
                hit = [b for b, mh in tr.tower_mh.items() if mh in tr.own_tower_mh]
                if len(hit) != 3:
                    print(f"[pruefung] eigene_tuerme.json {sorted(tr.own_tower_mh)} passt nicht zu den Tuermen "
                          f"{sorted(set(tr.tower_mh.values()))}, gewaehlte Tuerme {sorted(tr.tower_mh[b] for b in tr.towers)}"
                          f"{' (Struktur nicht gefunden!)' if getattr(tr, 'tower_pick_fallback', False) else ''} "
                          f"(Turm-Level geaendert?) -> Zuordnung ueber Einheiten")
            own = M["own"]
            hs = tk.get("hands") or []
            elx_now = tk.get("elx") or []
            act = None

            # ---------- alle Spieler-Objekte alt? (Elixier ueberall 0, obwohl Einheiten da) -> crmem neu ----------
            if (own is None or own < 0) and not args.from_file:
                ev = [v for v in (tk.get("elx") or []) if v is not None]
                if ev and all(v <= 0 for v in ev):
                    M["zero_all"] = M.get("zero_all") or wall
                    if wall - M["zero_all"] > 6 and wall - M.get("restarted", 0) > 30:
                        M["restarted"] = wall; M["zero_all"] = None
                        RESTART[0] = True
                else:
                    M["zero_all"] = None
            # ---------- wer bin ich? ----------
            if own is None or own < 0:
                ok = [i for i, h in enumerate(hs) if h]
                if tk.get("own", -1) >= 0:
                    own = tk["own"]
                elif len(ok) == 1:
                    own = ok[0]
                    print(f"[erkennung] eigener Spieler = {own} (einzige lesbare Hand)")
                elif M["probe"] is not None:
                    pr = M["probe"]
                    for p, h0 in pr["hands"].items():
                        h1 = hs[p] if p < len(hs) else None
                        if h1 and h0[0] not in h1 and p < len(elx_now) and elx_now[p] < pr["elx"][p]:
                            own = p
                            print(f"[erkennung] eigener Spieler = {p}")
                            break
                    if (own is None or own < 0) and wall - pr["t"] > 1.5:
                        # Hand nicht eindeutig: genau EIN Spieler hat seit dem Tipp Elixier verloren -> das bin ich
                        drop = [p for p in (0, 1) if p < len(elx_now) and p < len(pr["elx"]) and elx_now[p] is not None
                                and pr["elx"][p] is not None and elx_now[p] >= 0 and elx_now[p] <= pr["elx"][p] - 1]
                        if len(drop) == 1:
                            own = drop[0]
                            print(f"[erkennung] eigener Spieler = {own} (Elixier fiel nach dem Erkennungs-Zug)")
                    if own is None or own < 0:
                        if wall - pr["t"] > 3:
                            M["fails"] += 1
                            print(f"[erkennung] kein Ergebnis -- nochmal ({M['fails']})")
                            M["probe"] = None
                            if M["fails"] >= 5 and len(elx_now) == 2 and (elx_now[0] == 0) != (elx_now[1] == 0):
                                own = 0 if elx_now[1] == 0 else 1
                                print(f"[erkennung] Notloesung: Spieler {1 - own} klebt auf Elixier 0 -> eigener = {own}")
                elif args.live and len(hs) == 2 and all(hs) and wall - M["last_probe"] > 4:
                    cx, cy = CFG["card_slots_px"][slot_map[0]]
                    sx, sy = to_screen(*CFG["probe_cell"])
                    print(f"[erkennung] Erkennungs-Zug: Slot 1 ({cx},{cy}) -> ({sx:.0f},{sy:.0f})  Elixier {elx_now}")
                    adb_tap(cx, cy); time.sleep(0.06); adb_tap(sx, sy)
                    M["last_probe"] = wall
                    M["probe"] = {"t": wall, "hands": {0: hs[0], 1: hs[1]}, "elx": list(elx_now)}
                if own is None or own < 0:
                    if wall - last_status > CFG["status_every_s"]:
                        print(f"  warte: eigener Spieler unklar (hands={[bool(h) for h in hs]})"
                              f"{'' if args.live else '  -> im DRY_RUN mit --own 0/1 starten'}")
                        last_status = wall
                    if rec:
                        rec.tick(tk)
                    continue
                M["own"] = own
                M["src"] = own
                tr.own = own

            # ---------- Slot-Reihenfolge + Links/Rechts pruefen (am eigenen Zug) ----------
            lt = M["last_try"]
            if args.live and lt is not None and tr.hand[own] is not None and not lt.get("checked"):
                gone = [c for c in lt["hand"] if c not in tr.hand[own]]
                if len(gone) == 1:
                    j = lt["hand"].index(gone[0])
                    lt["checked"] = True
                    v = M["slot_votes"].setdefault((lt["screen"], j), 0) + 1
                    M["slot_votes"][(lt["screen"], j)] = v
                    cur = slot_map.index(lt["screen"])          # Speicher-Slot, der jetzt auf diesen Bildschirm-Slot zeigt
                    v_cur = M["slot_votes"].get((lt["screen"], cur), 0)
                    if j != lt["mem"] and v >= 5 and v >= 2 * v_cur + 2 and slot_map[j] != lt["screen"] \
                            and M.get("slot_changes", 0) < 2:
                        M["slot_changes"] = M.get("slot_changes", 0) + 1
                        # Tausch statt Ueberschreiben -> bleibt eine gueltige Zuordnung
                        other = slot_map.index(lt["screen"])
                        slot_map[other], slot_map[j] = slot_map[j], lt["screen"]
                        print(f"[pruefung] Bildschirm-Slot {lt['screen'] + 1} = Speicher-Slot {j + 1} -> angepasst {slot_map}")
                    M["pending_x"].append(lt)
            for q in list(M["pending_x"]):          # tatsaechliche Position der eigenen Einheit
                pl = next((pl for pl in reversed(tr.plays) if pl["p"] == own and pl["card"] == q["card"]
                           and abs(pl["t"] - tk["t"]) < 4000 and pl["first_yx"] is not None), None)
                if pl and own in tr.dirs and card_role(q["card"]) != "spell":
                    y, x = persp(pl["first_yx"], tr.dirs[own])
                    M["x_pairs"].append((q["x"], x))
                    if q.get("y") is not None and pl["first_yx"] is not None and pl.get("units"):
                        # v3: Platzierungs-Abweichung (Ziel - gesehen), nur Truppen/Gebaeude mit tp
                        M.setdefault("err_m_y", []).append(round(q["y"] - y, 4))
                        M.setdefault("err_m_x", []).append(round(q["x"] - x, 4))
                    M["pending_x"].remove(q)
                elif tk["t"] - q["t"] > 5000:
                    M["pending_x"].remove(q)
            if len(M["x_pairs"]) >= 8 and not M.get("x_checked"):
                a = np.mean([abs(i - o) for i, o in M["x_pairs"]])
                b = np.mean([abs((1 - i) - o) for i, o in M["x_pairs"]])
                M["x_checked"] = True
                if b + 0.2 < a and not x_flip:
                    x_flip = True
                    print(f"[pruefung] links/rechts ist gespiegelt (Abweichung {a:.2f} vs {b:.2f}) -> korrigiert")

            # ---------- hat crmem die Spieler-Reihenfolge geaendert? (Hand passt nicht mehr zum Deck) ----------
            if own is not None and own >= 0 and len(hs) == 2 and all(hs):
                mine, other = set(hs[own]), set(hs[1 - own])
                deck = M["own_deck"]
                if len(deck) >= 6 and len(mine - deck) >= 3 and len(other - deck) <= 1:
                    flip_src("Hand passt nicht mehr zum eigenen Deck")
                else:
                    deck.update(hs[own])
            elif own is not None and own >= 0 and own < len(hs) and hs[own]:
                M["own_deck"].update(hs[own])
            # ---------- Beweis ueber meine Tipps: wem wird der Zug zugeschrieben? ----------
            if own is not None and own >= 0:
                el_raw = tk.get("elx") or []
                for q in (0, 1):
                    v = el_raw[q] if q < len(el_raw) else None
                    if v is not None and v >= 0 and v != M["elx_last"][q]:
                        M["elx_last"][q] = v; M["elx_chg"][q] = tk["t"]
                for pl in tr.plays[M["ev_seen"]:]:
                    if not args.live:
                        break                              # ohne echte Tipps gibt es keinen Beweis
                    tps = [tp for tp in M["taps"][-6:] if 0 <= pl["t"] - tp <= 2500]
                    near = bool(tps)
                    mine_too = any(q["p"] == own and any(0 <= q["t"] - tp <= 2500 for tp in tps) for q in tr.plays[-8:])
                    if near and pl["p"] == 1 - own and not mine_too and not pl.get("inferred"):
                        M["foreign"] += 1
                    elif near and pl["p"] == own:
                        M["foreign"] = 0
                        M["unexpl"] = max(0, M.get("unexpl", 0) - 1)
                    elif pl["p"] == own and not pl.get("inferred") and not any(0 <= pl["t"] - tp <= 4000 for tp in M["taps"][-6:]):
                        # "meine" Hand spielt, obwohl ich nicht getippt habe -> das ist gar nicht mein Objekt
                        M["unexpl"] = M.get("unexpl", 0) + 1
                M["ev_seen"] = len(tr.plays)
                # mein Elixier klebt auf 0, das andere Objekt lebt -> ich lese ein altes Objekt
                if args.live and M["elx_last"][own] == 0 and tk["t"] - M["elx_chg"][own] > 8000 \
                        and tk["t"] - M["elx_chg"][1 - own] < 3000 and wall - M.get("last_flip", 0) > 15:
                    M["last_flip"] = wall
                    flip_src("mein Elixier klebt auf 0, das andere Objekt lebt")
                if M["foreign"] >= 2:
                    M["foreign"] = 0
                    flip_src("2x kurz nach meinem Tipp spielte das ANDERE Spieler-Objekt")
                if M.get("unexpl", 0) >= 3:
                    M["unexpl"] = 0
                    n_obj = len([v for v in (tk.get("elx") or []) if v is not None and v >= 0])
                    flip_src("3x spielte 'meine' Hand ohne meinen Tipp -> das ist der Gegner")
                    if n_obj < 2 and not args.from_file and wall - M.get("restarted", 0) > 30:
                        M["restarted"] = wall
                        RESTART[0] = True             # mein eigenes Objekt fehlt -> crmem frisch suchen lassen
            # ---------- kommen meine Zuege an? ----------
            if lt is not None and not lt.get("judged") and tr.hand[own] is not None:
                age_t = tk["t"] / 1000.0 - lt["t"]
                if lt["card"] not in tr.hand[own] or tr.elx(own) < lt["elx"] - 0.5:
                    lt["judged"] = True; M["miss"] = 0
                    if not lt.get("spell"):
                        M["y_shift"] = 0.0                 # Truppe kam an -> keine Verschiebung noetig
                elif age_t > 2.5 and args.live and any(pl["p"] == 1 - own and not pl.get("inferred") and lt["t"] * 1000 - 300 <= pl["t"] <= lt["t"] * 1000 + 1500
                                         and (pl["card"] == lt["card"] or (pl["card"] is None and pl["cost"] == card_cost(lt["card"])))
                                         for pl in tr.plays[-6:]):
                    # unser Tipp kam an, wurde aber beim ANDEREN Spieler-Objekt gezaehlt
                    lt["judged"] = True; M["miss"] = 0
                    flip_src(f"eigener Zug ({CARDS.get(lt['card'], ('?',))[0]}) erschien beim anderen Spieler")
                elif age_t > 2.5:
                    lt["judged"] = True; M["miss"] += 1
                    if not lt.get("spell"):
                        M["y_shift"] = min(0.3, M["y_shift"] + 0.1)   # nicht angekommen -> naechstes Mal weiter hinten
                    if M["miss"] >= 3:
                        M["miss"] = 0
                        M["pause_until"] = wall + 4.0
                        print("[pruefung] 3 Zuege hintereinander nicht angekommen (Karte noch auf der Hand, Elixier gleich) "
                              "-> 4 s Pause. Wenn das oefter kommt: Kalibrierung pruefen (python calibrate.py match)")
                        t_now = tk["t"]
                        if t_now - M["elx_chg"][own] > 8000 and t_now - M["elx_chg"][1 - own] < 4000:
                            flip_src("mein Elixier steht still, das andere Objekt lebt")
                        elif len(hs) == 2 and all(hs) and RESCAN[0] > M["start"]:
                            M["own"] = None
                            print("[erkennung] nach crmem-Neusuche: eigenen Spieler neu bestimmen")
                        elif not args.from_file and wall - M.get("restarted", 0) > 30:
                            M["restarted"] = wall
                            RESTART[0] = True         # Zuege kommen nicht an, Spieler-Objekt evtl. alt -> crmem frisch suchen lassen
                            print("[pruefung] Zuege kommen nicht an und kein Spieler-Wechsel erkannt -> crmem wird neu gestartet")

            # ---------- Laufrichtung unbekannt -> eigener Richtungs-Zug ----------
            if args.live and own not in tr.dirs and tr.hand[own] and wall - M["start"] > 6 \
                    and wall - M["dir_probe"] > 6 and tr.elx(own) >= 5:
                k = next((i for i, c in enumerate(tr.hand[own]) if card_role(c) not in (None, "spell", "building")), None)
                if k is not None:
                    cx, cy = CFG["card_slots_px"][slot_map[k]]
                    sx, sy = to_screen(*CFG["probe_cell"])
                    print(f"[erkennung] Laufrichtung unklar -> Richtungs-Zug Slot {k + 1} ({cx},{cy}) -> ({sx:.0f},{sy:.0f})")
                    adb_tap(cx, cy); time.sleep(0.06); adb_tap(sx, sy)
                    M["dir_probe"] = wall
                    M["taps"].append(tk["t"])

            # ---------- v3: Verzoegerung Tipp -> erste Einheit im Speicher messen ----------
            if args.live and own is not None and own >= 0:
                for pl in tr.plays[-8:]:
                    if pl["p"] != own or pl.get("lat_done") or pl.get("born0") is None:
                        continue
                    b0 = pl["born0"]
                    tps = [tp for tp in M["taps"][-8:] if 0 <= b0 - tp <= LAT_MAX * 1000]
                    pl["lat_done"] = True
                    if tps and card_role(pl["card"]) != "spell":
                        lat = (b0 - max(tps)) / 1000.0     # juengster Tipp vor der Einheit
                        if LAT_MIN <= lat <= LAT_MAX:
                            M.setdefault("lat_m", []).append(round(lat, 3))

            # ---------- Gegner-Zuege anzeigen ----------
            if own is not None and own >= 0:
                seen = M.setdefault("opp_seen", 0)
                opp = [pl for pl in tr.plays if pl["p"] == 1 - own]
                for pl in opp[seen:]:
                    if pl["first_yx"] is None and (tr.t - pl["t"]) < 2000:
                        break                            # Einheit noch nicht zugeordnet -> gleich nochmal
                    seen += 1
                    if pl["card"] is None and not pl["cost"]:
                        continue
                    nm = CARDS.get(pl["card"], (f"#{pl['card']}" if pl["card"] is not None else "?",))[0]
                    where = ""
                    if pl["first_yx"] is not None and own in tr.dirs:
                        yy, xx2 = persp(pl["first_yx"], tr.dirs[own])
                        where = f"  {'links' if xx2 < 0.45 else 'rechts' if xx2 > 0.55 else 'Mitte'}, " \
                                f"{'bei uns' if yy < 0.5 else 'bei ihm'} (y={yy:.2f})"
                    print(f"t={tr.rel_t():5.1f}s  [gegner] {nm} ({pl['cost'] or '?'}){where}"
                          f"  Gegner-Elixier {opp_elx_txt(tr, own)}")
                M["opp_seen"] = seen

            # ---------- Gegner-Einheiten OHNE erkannten Zug (z.B. wenn sein Elixier nicht lesbar ist) ----------
            # [gegner]-Zeilen oben entstehen nur aus erkannten Zuegen (Elixier-Abfall/Handwechsel). Einheiten, die der
            # Tracker sieht und dem Gegner zuordnet, aber keinem Zug, kamen bisher nie in die Anzeige.
            if own is not None and own >= 0:
                shown = M.setdefault("opp_units_shown", set())
                for u in list(tr.units.values()):
                    if u.b in shown or u.owner != 1 - own:
                        continue
                    shown.add(u.b)
                    if u.play is not None:
                        continue                         # kommt schon als Zug oben
                    nm = CARDS.get(u.card, (f"#{u.card}" if u.card is not None else "?",))[0]
                    yx = tr.yx_of(u, own)
                    print(f"t={tr.rel_t():5.1f}s  [gegner-einheit] {nm}  Max-HP {u.mh}  Wert {u.value:.1f} (geschaetzt aus Max-HP)"
                          f"{'' if yx is None else f'  y={yx[0]:.2f} x={yx[1]:.2f}'}  Gegner-Elixier {opp_elx_txt(tr, own)}")

            # ---------- Entscheidung ----------
            ready = tr.n >= 25 and own in tr.dirs and tr.hand[own]
            if not ready and wall - last_status > CFG["status_every_s"]:
                why = [w for w, bad in (("Anlauf", tr.n < 25), ("Laufrichtung", own not in tr.dirs),
                                        ("eigene Hand", not tr.hand[own])) if bad]
                n_opp = sum(1 for u in tr.units.values() if u.owner == 1 - own)
                n_own = sum(1 for u in tr.units.values() if u.owner == own)
                print(f"  warte: eigener={own}  fehlt: {', '.join(why)}  Elixier gelesen {tk.get('elx')}  "
                      f"Tracker: ich {tr.elx(own):.1f}, Gegner {opp_elx_txt(tr, own)}  Einheiten ich/Gegner {n_own}/{n_opp}")
                last_status = wall
            if ready:
                elixir = tr.elx(own)
                x = featurize(tr, own)
                hand, sf, legal = slot_info(tr, own)
                pp, ps, z, h2, v = pol.decide(x, sf, hand, legal)
                lg = np.log(pp[1] + 1e-9) - np.log(pp[0] + 1e-9) + shift
                p_tick = 1 / (1 + np.exp(-lg))           # Wahrscheinlichkeit, JETZT zu spielen
                now = tk["t"] / 1000.0
                # erst neu spielen, wenn der letzte Zug sichtbar angekommen ist (Hand/Elixier aktualisiert)
                # oder 2.5 s um sind -> kein Nachlegen auf veraltetem Stand
                waiting = lt is not None and not lt.get("judged") and now - lt["t"] < 2.5
                cool = now - M["last_play"] >= CFG["cooldown_s"] and wall >= M["pause_until"] and not waiting
                # fremde Hand? (z.B. altes/anderes Spieler-Objekt nach Match-Start: Hog/3M/Ram/Ice Golem)
                # -> nicht tippen, crmem frisch suchen lassen
                foreign = len(KNOWN_DECK) >= 6 and len([c for c in hand if c is not None and c not in KNOWN_DECK]) >= 3
                if foreign:
                    cool = False
                    if wall - M.get("foreign_warn", 0) > 10:
                        M["foreign_warn"] = wall
                        print(f"[pruefung] Hand {[CARDS.get(c, ('#%s' % c,))[0] for c in hand]} passt nicht zum eigenen Deck "
                              f"-> nicht spielen, crmem sucht neu")
                        if not args.from_file and wall - M.get("restarted", 0) > 30:
                            M["restarted"] = wall
                            RESTART[0] = True
                want, ch = (tactics.decide(tr, own, pol, x, hand, legal, ps, z, h2, v, p_tick, rng,
                                           args.greedy, explore) if cool else (False, None))
                if wall - last_status > CFG["status_every_s"]:
                    names = [CARDS.get(c, (f"#{c}",))[0] for c in hand]
                    print(f"  t={tr.rel_t():5.1f}s  Elixier {elixir:4.1f}/{opp_elx_txt(tr, own)}  Hand {names}  "
                          f"p={p_tick:.2f}  Wert {v:+.1f}  Tempo {tr.mult():.0f}x  "
                          f"Vorhalt {('%.2fs' % tactics.LEAD) if tactics.LEAD > 0 else 'aus'}  "
                          f"[diag: gemessen {tr.regen / 0.35714:.2f}x]")
                    last_status = wall
                if want and ch is not None:
                    k, c = ch["k"], ch["cell"]
                    if True:
                        cid = hand[k]
                        y, xx = cell_center(c)
                        if card_role(cid) != "spell":
                            y = max(0.02, y - M["y_shift"])
                        xs = 1 - xx if x_flip else xx
                        sx, sy = to_screen(y, xs)
                        name = CARDS.get(cid, (f"#{cid}",))[0]
                        print(f"t={tr.rel_t():5.1f}s  -> {name} ({card_cost(cid) or '?'})  Zelle {c} (y={y:.2f} x={xx:.2f})  "
                              f"[{ch['reason']} / {ch['src']}]  Zug-Wert {ch['q'] - v:+.1f}"
                              f"{'' if ch.get('sim') is None else f'  Sim {ch[chr(115)+chr(105)+chr(109)]:+.1f}'}  "
                              f"aus {ch['n_cands']} Kandidaten  px=({sx:.0f},{sy:.0f})"
                              f"{'' if args.live else '  (DRY_RUN)'}")
                        if args.live:
                            cx, cy = CFG["card_slots_px"][slot_map[k]]
                            adb_tap(cx, cy); time.sleep(0.06); adb_tap(sx, sy)
                        M["taps"].append(tk["t"])
                        act = {"p": own, "slot": k, "card": cid, "cell": c, "pp": round(float(p_tick), 3),
                               "ps": round(float(ps[k]), 3), "v": round(v, 2), "q": round(ch["q"], 2),
                               "src": ch["src"], "why": ch["reason"],
                               "sim": None if ch.get("sim") is None else round(ch["sim"], 2)}
                        M["last_play"] = now
                        M["plays"] += 1
                        M["last_try"] = {"t": now, "card": cid, "elx": elixir, "hand": list(hand), "mem": k,
                                         "spell": card_role(cid) == "spell",
                                         "screen": slot_map[k], "x": xx, "y": y}
            if rec:
                out = dict(tk)
                out["own"] = own
                if act:
                    out["act"] = act
                rec.tick(out)
    except KeyboardInterrupt:
        print("\n(gestoppt)")
        if rec:
            rec.close()
            if args.retrain_every and since_train > 0:
                print(f"[lernen] {since_train} neue Match(es) -> lerne jetzt daraus (nochmal Strg+C ueberspringt)")
                try:
                    retrain(args)
                except KeyboardInterrupt:
                    print("[lernen] uebersprungen -- Aufnahmen bleiben gespeichert")
    finally:
        if rec:
            rec.close()
        if proc:
            try:
                (PROC[0] if not args.from_file else proc).terminate()
            except Exception:
                pass
            if not args.from_file:
                kill_crmem()
                release_lock()


if __name__ == "__main__":
    main()