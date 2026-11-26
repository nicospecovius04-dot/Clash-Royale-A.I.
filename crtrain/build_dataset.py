#!/usr/bin/env python3
# build_dataset.py (v2) -- Aufnahmen (Replays + eigene Matches) -> Lern-Datensatz.
#
#   python build_dataset.py C:\crbot\crbot_data\*.jsonl C:\crbot\selbst\*.jsonl -o dataset
#
# Jede Episode laeuft ZWEIMAL durch den GameTracker (tracker.py):
#   1. Durchlauf: Tuerme/Seiten/Laufrichtung/Zuege bestimmen
#   2. Durchlauf: mit festen Vorgaben -> Merkmale (features.py) + Bilanz Phi je Tick
# Samples: Entscheidungs-Momente (Zug: welcher Slot, welche Zelle) und Warte-Momente.
# Bewertung je Sample: n-Step (8 s) Bilanz-Aenderung + gamma^dt * Wert des Folgezustands
# (wird im Training vom Kritiker geschaetzt) bzw. Match-Ergebnis am Ende.
# Eigene Matches zaehlen mehr als Replays, je mehr eigene Matches es gibt.
import sys, json, glob, random, argparse, os
from collections import Counter, defaultdict
import numpy as np

from cards import CARDS, register
from tracker import GameTracker, persp, player_hand, card_cost, card_role, pos_key
from features import (featurize, slot_info, placement_mask, cell_of, action_feats, FEAT_DIM, N_CELLS,
                      SLOT_FEAT, AF_DIM, X_BINS, Y_BINS, FEATURE_VERSION)

import sim as SIM
HORIZON_S = 8.0          # Bilanz-Fenster
GAMMA = 0.97             # Abzinsung pro Sekunde fuer den Folgezustand
NOOP_RATIO = 3           # Warte-Samples je Zug
MIN_NOOP = 20


def load_ticks(paths):
    out = []
    for p in paths:
        for ln in open(p, encoding="utf-8", errors="ignore"):
            ln = ln.strip()
            if not ln.startswith("{"):
                continue
            try:
                out.append((p, json.loads(ln)))
            except json.JSONDecodeError:
                pass
    return out


def split_episodes(ticks, gap_ms=20000, with_file=False):
    # gap 20 s: crmem kann bei einer Spieler-Neusuche einige Sekunden haengen -> Match nicht zerschneiden
    eps, cur, cur_file, last_full = [], [], None, None
    files = []
    for f, tk in ticks:
        if cur and (f != cur_file or tk["t"] - cur[-1]["t"] > gap_ms or tk["t"] < cur[-1]["t"]):
            eps.append(cur); files.append(cur_file); cur = []
        cur_file = f
        if not tk.get("ents"):
            if cur and last_full is not None and tk["t"] - last_full > 2000:
                eps.append(cur); files.append(cur_file); cur = []
            continue
        last_full = tk["t"]
        cur.append(tk)
    if cur:
        eps.append(cur); files.append(cur_file)
    keep = [(e, f) for e, f in zip(eps, files) if len(e) >= 50]
    return keep if with_file else [e for e, _ in keep]


def learn_norms(episodes):
    """Normierung je Positions-Layout (Komponenten-Klasse pc + Feld po). Layouts, die keine
    echte Position sind (z.B. ein Zeitzaehler, der bei BEIDEN Teams gleich waechst), fliegen raus."""
    ys, xs = defaultdict(list), defaultdict(lambda: {0: defaultdict(list), 2: defaultdict(list)})
    dsign = defaultdict(Counter)
    for ep in episodes:
        for tk in ep:
            for e in tk["ents"]:
                pos = e.get("pos")
                if not pos or pos[1] is None:
                    continue
                k = pos_key(e)
                ys[k].append(pos[1])
                if e.get("d"):
                    dsign[k][e["b"], e["d"]] = 1
                for xi in (0, 2):
                    v = pos[xi]
                    if v is not None and abs(v) < 1000:
                        xs[k][xi][e["b"]].append(v)
    norms = {}
    for k, vals in ys.items():
        if len(vals) < 20:
            continue
        signs = Counter(d for (_, d) in dsign[k])
        n = sum(signs.values())
        if n >= 6 and min(signs.get(1, 0), signs.get(-1, 0)) < 0.1 * n:
            print(f"  Positions-Layout {k} verworfen: alle Einheiten 'laufen' gleich ({dict(signs)}) "
                  f"-> wohl keine Position")
            continue
        lo, hi = np.percentile(vals, 1), np.percentile(vals, 99)
        best, best_score, best_rng = None, 0.0, None
        for xi in (0, 2):
            per = [np.asarray(v) for v in xs[k][xi].values() if len(v) >= 3]
            if len(per) < 3:
                continue
            within = float(np.mean([p.std() for p in per]))
            across = float(np.std([p.mean() for p in per]))
            score = across / (within + 1e-6)          # x: zwischen Einheiten verschieden, pro Einheit stabil
            if score > best_score:
                allv = np.concatenate(per)
                best, best_score = xi, score
                best_rng = [float(np.percentile(allv, 1)), float(np.percentile(allv, 99))]
        norms[k] = {"y": [float(lo), float(hi)], "xi": best, "x": best_rng}
    return norms


def usable(ep):
    if any(tk.get("hand") or any(tk.get("hands") or []) for tk in ep):
        return True
    return len({tuple(tk.get("elx") or []) for tk in ep}) > 1


def own_of(ep):
    c = Counter(tk.get("own") for tk in ep if tk.get("own") is not None and tk.get("own") >= 0)
    if not c:
        return None
    o, n = c.most_common(1)[0]
    return o if n > 0.5 * len(ep) else None


def run_pass1(ep, norms):
    tr = GameTracker(norms)
    for tk in ep:
        tr.update(tk)
    return tr


def tick_index(ep):
    return {tk["t"]: i for i, tk in enumerate(ep)}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("logs", nargs="+")
    ap.add_argument("-o", "--out", default="dataset")
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--nur-selbst", action="store_true",
                    help="nur aus eigenen Matches lernen (Replays nur fuer Positions-Normierung + Kartenwissen)")
    ap.add_argument("--kartenwerte", default=os.path.join(os.path.dirname(os.path.abspath(__file__)), "kartenwerte.json"))
    args = ap.parse_args()
    try:
        KW = json.load(open(args.kartenwerte, encoding="utf-8"))
    except Exception:
        KW = None
    random.seed(args.seed)

    paths = sorted({p for g in args.logs for p in glob.glob(g)})
    pairs = split_episodes(load_ticks(paths), with_file=True)
    pairs = [(e, f) for e, f in pairs if usable(e)]
    for g in args.logs:
        print(f"  {g}: {len(glob.glob(g))} Datei(en)")
    print(f"{len(paths)} Dateien -> {len(pairs)} Episoden")
    if not pairs:
        sys.exit("keine Episoden gefunden")
    episodes = [e for e, _ in pairs]
    norms = learn_norms(episodes)
    print(f"Positions-Normierung fuer {len(norms)} Layout(s)")

    # ---------- 1. Durchlauf: Zuege, Seiten, Max-HP -> Karte ----------
    pass1, mh_votes, cost_votes = [], defaultdict(Counter), defaultdict(Counter)
    for ep in episodes:
        tr = run_pass1(ep, norms)
        pass1.append(tr)
        for pl in tr.plays:
            if pl["card"] is None:
                continue
            for b in pl["units"]:
                pass
        # Max-HP der Einheiten eines benannten Zugs -> Karte (fuer Gegner ohne lesbare Hand)
        seen = {}
        for tk in ep:
            for e in tk["ents"]:
                seen.setdefault(e["b"], e["mh"])
        for pl in tr.plays:
            if pl["card"] is not None and len(pl["units"]) == 1:
                mh = seen.get(pl["units"][0])
                if mh:
                    mh_votes[str(mh)][pl["card"]] += 1
            if pl["card"] is not None and card_cost(pl["card"]) is None and pl["cost"]:
                cost_votes[pl["card"]][pl["cost"]] += 1
    mh_card = {k: v.most_common(1)[0][0] for k, v in mh_votes.items() if v.most_common(1)[0][1] >= 2}
    extra = {}
    for cid, votes in cost_votes.items():
        tot = sum(votes.values())
        extra[str(cid)] = max(c for c, n in votes.items() if n >= 0.25 * tot)
        register(cid, extra[str(cid)])
    if extra:
        print(f"Neue Karten (Kosten gelernt): {extra}")

    # Gewichte: eigene Matches dominieren, je mehr es gibt; neuere zaehlen mehr
    owns = [own_of(ep) for ep in episodes]
    own_idx = [i for i, o in enumerate(owns) if o is not None]
    n_own = len(own_idx)
    w_replay = max(0.25, 1.0 - n_own / (n_own + 30.0))
    order = sorted(own_idx, key=lambda i: episodes[i][0]["t"], reverse=True)
    recency = {i: 0.5 ** (r / 150.0) for r, i in enumerate(order)}
    if args.nur_selbst:
        w_replay = 0.0
        if n_own == 0:
            sys.exit("--nur-selbst: noch keine eigenen Matches -- erst spielen lassen")
    print(f"Eigene Matches: {n_own}, Replays: {len(episodes) - n_own}  -> Replay-Gewicht {w_replay:.2f}"
          f"{'  (NUR SELBSTSPIEL: Replays lernen nicht mit)' if args.nur_selbst else ''}")

    # ---------- 2. Durchlauf: Merkmale + Bilanz ----------
    S = defaultdict(list)
    card_stats, counter_stats = defaultdict(list), defaultdict(list)
    results = Counter()
    stats = Counter()
    vocab = set()
    for ei, (ep, tr1) in enumerate(zip(episodes, pass1)):
        if len(tr1.dirs) < 2:
            stats["ohne_richtung"] += 1
            continue
        own = owns[ei]
        if args.nur_selbst and own is None:
            continue                                   # Replay: nur fuer Normierung/Kartenwissen
        tix = tick_index(ep)
        times = [tk["t"] for tk in ep]
        last = len(ep) - 1

        def k_after(i):
            t_end = times[i] + HORIZON_S * 1000
            j = i
            while j < last and times[j] < t_end:
                j += 1
            return j

        # Entscheidungs-Momente aus Durchlauf 1
        acts = {i: tk["act"] for i, tk in enumerate(ep) if tk.get("act")}
        dec = []                                   # (i_feat, p, play)
        used_acts = set()
        for pl in tr1.plays:
            i = tix.get(pl["t"])
            if i is None or i == 0:
                continue
            p = pl["p"]
            # passende Bot-Aktion (eigene Matches): bis 3 s vor dem Zug, gleiche Karte
            ia = None
            for j in range(i, max(-1, i - 16), -1):
                a = acts.get(j)
                if a and a.get("p") == p and j not in used_acts and (a.get("card") == pl["card"] or pl["card"] is None):
                    ia = j; break
            if ia is not None:
                used_acts.add(ia)
            dec.append((ia if ia is not None else i - 1, p, pl, acts.get(ia) if ia is not None else None))
        persp_players = [p for p in (0, 1)]
        busy = defaultdict(set)
        for i_feat, p, pl, _ in dec:
            for j in range(i_feat - 8, i_feat + 9):
                busy[p].add(j)
        waits = []
        for p in persp_players:
            n_p = sum(1 for d in dec if d[1] == p)
            cand = [j for j in range(1, last) if j not in busy[p]]
            for j in random.sample(cand, min(len(cand), max(MIN_NOOP, NOOP_RATIO * n_p))):
                waits.append((j, p))
        need = defaultdict(set)
        for i_feat, p, _, _ in dec:
            need[i_feat].add(p); need[k_after(i_feat)].add(p)
        for j, p in waits:
            need[j].add(p); need[k_after(j)].add(p)

        # Zelle je Zug vorab (Bot-Aktion, sonst erste beobachtete Position der Einheit)
        dec_cell = {}
        for i_feat, p, pl, act in dec:
            c = -1
            if act and act.get("cell") is not None:
                c = int(act["cell"])
            elif pl["first_yx"] is not None:
                y, x = persp(pl["first_yx"], tr1.dirs[p])
                c = cell_of(y, x)
            dec_cell[(i_feat, p)] = c
        af = {}
        simv = {}

        tr = GameTracker(norms, mh_card)
        tr.preset(tr1.tower_side, tr1.tower_lane, tr1.dirs)
        phi0 = np.zeros(len(ep), np.float32)
        feat, slot, threat = {}, {}, {}
        dec_cards = {(i_feat, p): pl["card"] for i_feat, p, pl, _ in dec}
        for i, tk in enumerate(ep):
            tr.update(tk)
            phi0[i] = tr.phi(0)
            for p in need.get(i, ()):
                feat[(i, p)] = featurize(tr, p)
                hand, sf, legal = slot_info(tr, p)
                card = dec_cards.get((i, p))
                cm = placement_mask(tr, p, card)
                slot[(i, p)] = (hand, sf, legal, cm)
                if hand:
                    vocab.update(hand)
                if card is not None and dec_cell.get((i, p), -1) >= 0:
                    af[(i, p)] = action_feats(tr, p, card, dec_cell[(i, p)])
                    if KW is not None:                   # Simulator-Selbstpruefung: Vorhersage merken
                        from features import cell_center as _cc
                        res, cov = SIM.evaluate(tr, KW, p, [(card, _cc(dec_cell[(i, p)]))])
                        if res and res[0] is not None:
                            simv[(i, p)] = res[0]
                if (i, p) in dec_cards:                 # Bedrohung fuer die Konter-Statistik
                    best, bv = None, 0.0
                    for u in tr.units.values():
                        yx = tr.yx_of(u, p)
                        if u.owner == 1 - p and yx and yx[0] < 0.5 and u.value > bv and u.card is not None:
                            best, bv = u.card, u.value
                    threat[(i, p)] = best
        dur = (times[-1] - times[0]) / 1000.0
        complete = dur >= 150 or tr.crowns(0) or tr.crowns(1)
        tr.finalize()
        out0, res0 = tr.outcome(0)
        if complete:
            results[{1: "Sieg P0", -1: "Sieg P1", 0: "unentschieden"}[res0]] += 1
        else:
            results["unvollstaendig"] += 1
        p2plays = {(pl["p"], pl["t"]): pl for pl in tr.plays}
        # Monte-Carlo-Rueckgabe bis zum Ende (abgezinst), aus Sicht von Spieler 0; Anker fuer den Kritiker
        G0 = np.zeros(len(ep), np.float32)
        G0[last] = out0 if complete else 0.0
        for i in range(last - 1, -1, -1):
            g = GAMMA ** ((times[i + 1] - times[i]) / 1000.0)
            G0[i] = (phi0[i + 1] - phi0[i]) + g * G0[i + 1]
        # Ergebnis aus Sicht von Spieler 1 ist nicht einfach -out0 (Kronen-Bonus symmetrisch -> doch)

        def add(i_feat, p, y_play, y_slot, y_cell, card):
            k = k_after(i_feat)
            sgn = 1.0 if p == 0 else -1.0
            r = sgn * float(phi0[k] - phi0[i_feat])
            if k == last and complete:
                r += out0 * sgn
                disc = 0.0
            else:
                disc = GAMMA ** ((times[k] - times[i_feat]) / 1000.0)
            hand, sf, legal, cm = slot[(i_feat, p)]
            if own is None:
                wp = w_replay
            elif p == own:
                wp = recency.get(ei, 1.0)
            else:
                wp = 0.0                                 # Gegner im eigenen Match: nur Kritiker
            S["X"].append(feat[(i_feat, p)]); S["Xn"].append(feat[(k, p)])
            S["R"].append(r); S["D"].append(disc); S["G"].append(sgn * float(G0[i_feat]))
            S["y_play"].append(y_play); S["y_slot"].append(y_slot); S["y_cell"].append(y_cell)
            S["sf"].append(sf); S["slot_legal"].append(legal)
            S["hand"].append([c if c is not None else -1 for c in (hand or [None] * 4)][:4])
            S["cell_mask"].append(cm)
            S["w_pol"].append(wp); S["w_val"].append(1.0)
            S["own"].append(1 if own is not None else 0); S["ep"].append(ei)
            S["SIM"].append(simv.get((i_feat, p), np.nan) if y_play == 1 else np.nan)
            a = af.get((i_feat, p)) if y_play == 1 else None
            S["AF"].append(a if a is not None else np.zeros(AF_DIM, np.float32))
            S["w_q"].append(1.0 if a is not None else 0.0)
            return r

        for i_feat, p, pl, act in dec:
            hand = slot[(i_feat, p)][0]
            card = pl["card"]
            y_slot = hand.index(card) if (hand and card in hand) else -1
            y_cell = dec_cell.get((i_feat, p), -1)
            if act and act.get("cell") is not None:
                stats["zelle_aus_aktion"] += 1
            if y_cell >= 0 and not slot[(i_feat, p)][3][y_cell]:
                slot[(i_feat, p)][3][y_cell] = True          # beobachtete Zelle ist offensichtlich erlaubt
            if y_slot >= 0:
                stats["zug_mit_karte"] += 1
            if y_cell < 0:
                stats["zug_ohne_zelle"] += 1
            if y_slot >= 0:
                slot[(i_feat, p)][2][y_slot] = True              # wurde gespielt -> war offensichtlich bezahlbar
            r = add(i_feat, p, 1, y_slot, y_cell, card)
            if card is not None and (own is None or p == own):
                card_stats[card].append(r)
                thr = threat.get((i_feat, p))
                if thr is not None:
                    counter_stats[(card, thr)].append(r)
        for j, p in waits:
            add(j, p, 0, -1, -1, None)
        stats["episoden"] += 1

    if not S["X"]:
        sys.exit("keine Samples erzeugt")
    arr = {
        "X": np.stack(S["X"]).astype(np.float32), "Xn": np.stack(S["Xn"]).astype(np.float32),
        "R": np.asarray(S["R"], np.float32), "D": np.asarray(S["D"], np.float32),
        "G": np.asarray(S["G"], np.float32),
        "y_play": np.asarray(S["y_play"], np.int64), "y_slot": np.asarray(S["y_slot"], np.int64),
        "y_cell": np.asarray(S["y_cell"], np.int64), "sf": np.stack(S["sf"]).astype(np.float32),
        "slot_legal": np.stack(S["slot_legal"]).astype(bool), "hand": np.asarray(S["hand"], np.int64),
        "cell_mask": np.stack(S["cell_mask"]).astype(bool), "w_pol": np.asarray(S["w_pol"], np.float32),
        "w_val": np.asarray(S["w_val"], np.float32), "own": np.asarray(S["own"], np.int8),
        "AF": np.stack(S["AF"]).astype(np.float32), "w_q": np.asarray(S["w_q"], np.float32),
        "SIM": np.asarray(S["SIM"], np.float32),
        "ep": np.asarray(S["ep"], np.int32),
    }
    np.savez_compressed(args.out + ".npz", **arr)
    # Wie oft wird pro Tick wirklich gespielt? (der Datensatz hat absichtlich mehr Zuege
    # als die Wirklichkeit) -> Korrektur fuer die Live-Entscheidung pro Tick
    n_play_ticks = sum(len(tr.plays) for tr in pass1)
    n_ticks = sum(2 * len(ep) for ep in episodes)
    p_true = max(1e-4, n_play_ticks / max(1, n_ticks))
    p_ds = max(1e-4, float(np.mean(arr["y_play"])))
    shift = float(np.log((p_true / (1 - p_true)) / (p_ds / (1 - p_ds))))
    sm = np.isfinite(arr["SIM"])
    sim_r, n_sim = 0.0, int(sm.sum())
    if n_sim >= 10 and arr["SIM"][sm].std() > 1e-6 and arr["R"][sm].std() > 1e-6:
        sim_r = float(np.corrcoef(arr["SIM"][sm], arr["R"][sm])[0, 1])
    sim_sd = float(max(0.5, arr["SIM"][sm].std())) if n_sim >= 10 else 3.0
    meta = {"feature_version": FEATURE_VERSION, "sim_r": sim_r, "n_sim": n_sim, "sim_sd": sim_sd, "feat_dim": FEAT_DIM, "n_cells": N_CELLS, "af_dim": AF_DIM,
            "n_q": int(np.sum(arr["w_q"] > 0)),
            "play_logit_shift": shift,
            "n_spell_cells": int(sum(1 for h, s, c in zip(S["hand"], S["y_slot"], S["y_cell"])
                                     if s >= 0 and c >= 0 and card_role(h[s]) == "spell")),
            "x_bins": X_BINS, "y_bins": Y_BINS, "norms": norms, "mh_card": mh_card,
            "extra_cards": extra, "card_vocab": sorted(int(c) for c in vocab if c is not None and c >= 0),
            "horizon_s": HORIZON_S, "gamma": GAMMA, "n_own_matches": n_own, "nur_selbst": bool(args.nur_selbst)}
    json.dump(meta, open(args.out + "_meta.json", "w"), indent=1)

    yp = arr["y_play"]
    print(f"Samples: {len(yp)}  (Zuege {int(yp.sum())}, Warten {int((yp == 0).sum())})  "
          f"Karten im Deck-Wissen: {len(meta['card_vocab'])}")
    print(f"Zuege: mit Karte {stats['zug_mit_karte']}, ohne Zelle {stats['zug_ohne_zelle']}, "
          f"Zelle aus Bot-Aktion {stats['zelle_aus_aktion']}, Episoden ohne Laufrichtung {stats['ohne_richtung']}")
    print(f"Zugbewerter: {meta['n_q']} Zuege mit Karte + Zelle")
    print(f"Simulator-Pruefung: {n_sim} Zuege simuliert, Treffsicherheit r={sim_r:+.2f} -> "
          f"{'wird live genutzt' if (n_sim >= 30 and sim_r >= 0.1) else 'noch aus (zu wenig gemessen oder zu ungenau)'}"
          if KW is not None else "Simulator-Pruefung: keine kartenwerte.json -> Simulator aus")
    R = arr["R"]
    print(f"Bewertung (8 s, ohne Folgezustand): Zuege O {R[yp == 1].mean():+.2f}, Warten O {R[yp == 0].mean():+.2f} "
          f"| Ergebnisse {dict(results)}")
    name = lambda c: CARDS[c][0] if c in CARDS else f"#{c}"
    best = sorted(((np.mean(v), len(v), k) for k, v in card_stats.items() if len(v) >= 3), reverse=True)
    if best:
        print("Karten nach O Bilanz (mind. 3 Zuege):")
        for m, n, k in best[:8]:
            print(f"   {name(k):<20} {m:+5.2f} Elixier  (n={n})")
    cnt = sorted(((np.mean(v), len(v), k) for k, v in counter_stats.items() if len(v) >= 2), reverse=True)
    if cnt:
        print("Beste Konter (unsere Karte gegen Bedrohung auf unserer Haelfte, mind. 2x):")
        for m, n, (o, t) in cnt[:10]:
            print(f"   {name(o):<18} gegen {name(t):<18} {m:+5.2f} Elixier  (n={n})")
    json.dump({"cards": {name(k): [float(np.mean(v)), len(v)] for k, v in card_stats.items()},
               "counters": [[name(o), name(t), float(np.mean(v)), len(v)] for (o, t), v in counter_stats.items()]},
              open(args.out + "_bewertung.json", "w"), indent=1, ensure_ascii=False)
    print(f"-> {args.out}.npz + {args.out}_meta.json + {args.out}_bewertung.json")


if __name__ == "__main__":
    main()
