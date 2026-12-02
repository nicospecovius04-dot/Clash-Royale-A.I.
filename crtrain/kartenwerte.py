#!/usr/bin/env python3
# kartenwerte.py -- misst Kartenwerte aus deinen Aufnahmen (Replays + eigene Matches):
#   Lebenspunkte (aus dem Speicher, exakt), Lauftempo (Kacheln/s), Reichweite (wo sie zum
#   Angreifen stehen bleiben), Schaden pro Sekunde (statistisch: HP-Verlust eines Gegners wird
#   auf die stehenden Angreifer in Reichweite verteilt), dazu Turm-Schaden.
# Ein Wert gilt erst als GEMESSEN, wenn genug Beobachtungen da sind -- sonst bleibt er leer,
# und der Simulator rechnet mit dieser Karte nicht (keine erfundenen Zahlen).
#
#   python kartenwerte.py C:\crbot\crbot_data\*.jsonl C:\crbot\selbst\*.jsonl -o kartenwerte.json
import sys, json, glob, argparse, math
from collections import defaultdict
import numpy as np

from build_dataset import load_ticks, split_episodes, learn_norms, usable
from tracker import GameTracker, card_role
from cards import CARDS
import knowledge as KN

L, W = KN.ARENA_L, KN.ARENA_W
MIN_SPEED_UNITS, MIN_RANGE, MIN_DPS_T = 4, 4, 8.0     # Mindest-Beobachtungen
STILL, MOVE = 0.08, 0.25                              # Kacheln/s


def tower_spots(tr):
    """-> Liste (spieler, art, b, Y, X) in Roh-Kacheln (Lage der Tuerme: Standard-Aufstellung)"""
    out = []
    for p in (0, 1):
        if p not in tr.dirs:
            continue
        tw = tr.towers_of(p)
        for key, (y, x) in (("K", (0.08, 0.5)), ("L", (0.19, 0.19)), ("R", (0.19, 0.81))):
            b = tw.get(key)
            if b is None or tr.tower_frac(b) <= 0:
                continue
            if tr.dirs[p] < 0:
                y = 1 - y                              # wie tracker.persp v4h: nur y spiegeln
            out.append((p, "K" if key == "K" else "P", b, y * L, x * W))
    return out


def measure(episodes, norms):
    speed_u = defaultdict(list)                 # (card, b) -> Geschwindigkeiten
    rng = defaultdict(list)
    hp = defaultdict(list)
    dmg = defaultdict(float)
    eng = defaultdict(float)
    for ep in episodes:
        tr = GameTracker(norms)
        prev = {}                               # b -> (Y, X, t, hp, moving)
        tprev = None
        for tk in ep:
            tr.update(tk)
            if len(tr.dirs) < 2:
                continue
            t = tk["t"] / 1000.0
            dt = 0.0 if tprev is None else t - tprev
            tprev = t
            if dt <= 0 or dt > 1.0:
                prev = {}
                continue
            towers = tower_spots(tr)
            cur = {}
            for b, u in tr.units.items():
                if u.yx is None or u.owner is None:
                    continue
                Y, X = u.yx[0] * L, u.yx[1] * W
                pv = prev.get(b)
                v = None if pv is None else math.hypot(Y - pv[0], X - pv[1]) / dt
                moving = v is not None and v > MOVE
                still = v is not None and v < STILL
                cur[b] = (Y, X, t, u.hp, moving if v is not None else (pv[4] if pv else False), still)
                if u.card is not None:
                    hp[u.card].append(u.mh)
                    if moving and v < 6.0:
                        speed_u[(u.card, b)].append(v)
            # Reichweite: von laufen -> stehen, naechster passender Gegner
            for b, c in cur.items():
                u = tr.units[b]
                pv = prev.get(b)
                if u.card is None or pv is None or not pv[4] or not c[5]:
                    continue
                d = nearest_enemy(tr, u, c, cur, towers)
                if d is not None and d < 8.0:
                    rng[u.card].append(d)
            # Schaden verteilen
            for b, c in cur.items():
                pv = prev.get(b)
                if pv is None:
                    continue
                dh = pv[3] - c[3]
                if dh <= 0:
                    continue
                victim = tr.units[b]
                att = attackers(tr, victim, c, cur, towers, rng)
                for key in att:
                    dmg[key] += dh / len(att)
            # Einsatzzeit
            for b, c in cur.items():
                u = tr.units[b]
                if u.card is None or not c[5]:
                    continue
                r = med(rng.get(u.card)) or 6.0
                d = nearest_enemy(tr, u, c, cur, towers)
                if d is not None and d <= r + 1.0:
                    eng[u.card] += dt
            for (p, kind, tb, Y, X) in towers:
                if any(tr.units[b].owner == 1 - p and math.hypot(c[0] - Y, c[1] - X) <= 7.5
                       for b, c in cur.items()):
                    eng["tower_" + kind] += dt
            prev = {b: c for b, c in cur.items()}
    out = {"cards": {}, "towers": {}}
    per_card = defaultdict(list)
    for (card, b), vs in speed_u.items():
        if len(vs) >= 3:
            per_card[card].append(float(np.median(vs)))
    for card in set(list(hp) + list(per_card) + list(rng) + [k for k in dmg if isinstance(k, int)]):
        e = {"name": CARDS[card][0] if card in CARDS else f"#{card}"}
        if hp.get(card):
            e["hp"] = float(np.median(hp[card]))
        if len(per_card.get(card, [])) >= MIN_SPEED_UNITS:
            e["speed"] = float(np.median(per_card[card]))
        e["n_speed"] = len(per_card.get(card, []))
        if len(rng.get(card, [])) >= MIN_RANGE:
            e["range"] = float(np.median(rng[card]))
        e["n_range"] = len(rng.get(card, []))
        if eng.get(card, 0) >= MIN_DPS_T and dmg.get(card, 0) > 0:
            e["dps"] = float(dmg[card] / eng[card])
        e["t_dps"] = round(eng.get(card, 0.0), 1)
        out["cards"][str(card)] = e
    for kind in ("P", "K"):
        k = "tower_" + kind
        if eng.get(k, 0) >= MIN_DPS_T and dmg.get(k, 0) > 0:
            out["towers"][kind] = {"dps": float(dmg[k] / eng[k]), "range": 7.5, "t": round(eng[k], 1)}
    return out


def med(v):
    return float(np.median(v)) if v and len(v) >= 2 else None


def can_hit(att_card, victim_card):
    if att_card is None:
        return True
    ta = KN.T(att_card)
    if victim_card is not None and KN.T(victim_card)["air"] and not ta["hits_air"]:
        return False
    return True


def nearest_enemy(tr, u, c, cur, towers):
    best = None
    bldg = KN.T(u.card)["bldg"] if u.card is not None else False
    if not bldg:
        for b2, c2 in cur.items():
            v = tr.units[b2]
            if v.owner != 1 - u.owner or not can_hit(u.card, v.card):
                continue
            d = math.hypot(c2[0] - c[0], c2[1] - c[1])
            best = d if best is None or d < best else best
    for (p, kind, tb, Y, X) in towers:
        if p != 1 - u.owner:
            continue
        d = max(0.0, math.hypot(Y - c[0], X - c[1]) - (2.0 if kind == "K" else 1.5))
        best = d if best is None or d < best else best
    return best


def attackers(tr, victim, c, cur, towers, rng):
    out = []
    for b2, c2 in cur.items():
        a = tr.units[b2]
        if a.owner != 1 - victim.owner or a.card is None or not c2[5]:
            continue
        if not can_hit(a.card, victim.card) or (KN.T(a.card)["bldg"]):
            continue
        r = med(rng.get(a.card)) or 6.0
        if math.hypot(c2[0] - c[0], c2[1] - c[1]) <= r + 1.0:
            out.append(a.card)
    for (p, kind, tb, Y, X) in towers:
        if p == 1 - victim.owner and math.hypot(Y - c[0], X - c[1]) <= 7.5:
            out.append("tower_" + kind)
    return out


def load(path):
    try:
        return json.load(open(path, encoding="utf-8"))
    except Exception:
        return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("logs", nargs="+")
    ap.add_argument("-o", "--out", default="kartenwerte.json")
    args = ap.parse_args()
    paths = sorted({p for g in args.logs for p in glob.glob(g)})
    eps = [e for e in split_episodes(load_ticks(paths)) if usable(e)]
    if not eps:
        sys.exit("keine Episoden")
    norms = learn_norms(eps)
    kw = measure(eps, norms)
    kw["n_episodes"] = len(eps)
    json.dump(kw, open(args.out, "w", encoding="utf-8"), indent=1, ensure_ascii=False)
    full = [e for e in kw["cards"].values() if all(k in e for k in ("speed", "range", "dps"))]
    print(f"Kartenwerte aus {len(eps)} Episoden: {len(kw['cards'])} Karten gesehen, "
          f"{len(full)} komplett gemessen (Tempo + Reichweite + Schaden), Tuerme: {list(kw['towers'])}")
    for e in sorted(full, key=lambda e: -e["t_dps"])[:10]:
        print(f"   {e['name']:<18} HP {e.get('hp', 0):6.0f}  Tempo {e['speed']:.2f} K/s  "
              f"Reichweite {e['range']:.1f} K  Schaden {e['dps']:.0f}/s  (Einsatz {e['t_dps']:.0f} s)")
    print(f"-> {args.out}")


if __name__ == "__main__":
    main()
