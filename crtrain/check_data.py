# check_data.py -- Diagnose der gesammelten collect-Dateien
# Nutzung: python check_data.py C:\crbot\data\*.jsonl
import sys, json, glob
from collections import Counter

from build_dataset import load_ticks, split_episodes, learn_norms
from tracker import GameTracker, player_hand
from cards import CARDS


def nm(c):
    return CARDS[c][0] if c in CARDS else f'#{c}'


def show(path):
    ticks = []
    for ln in open(path, encoding="utf-8", errors="ignore"):
        try:
            ticks.append(json.loads(ln))
        except Exception:
            pass
    print(f"\n=== {path}: {len(ticks)} Ticks")
    if not ticks:
        return
    has_hands_key = sum(1 for t in ticks if "hands" in t)
    print(f"  Ticks mit 'hands'-Feld: {has_hands_key}   mit 'hand': {sum(1 for t in ticks if t.get('hand'))}")
    nplayers = max(len(t.get("elx") or []) for t in ticks)
    for p in range(nplayers):
        hs = [tuple(player_hand(t, p)) for t in ticks if player_hand(t, p)]
        changes, gone_sizes = 0, Counter()
        prev = None
        for h in hs:
            if prev is not None and h != prev:
                changes += 1
                gone_sizes[len(list((Counter(prev) - Counter(h)).elements()))] += 1
            prev = h
        elx = [(t.get("elx") or [None] * nplayers)[p] for t in ticks]
        drops = sum(1 for a, b in zip(elx, elx[1:]) if a is not None and b is not None and 0 <= b < a)
        print(f"  Spieler {p}: Hand lesbar in {len(hs)} Ticks, verschiedene Haende {len(set(hs))}, "
              f"Wechsel {changes} (Karten weg pro Wechsel: {dict(gone_sizes)}), Elixir-Abfaelle {drops}, "
              f"Elixir-Werte {sorted(set(e for e in elx if e is not None))[:12]}")
        if hs:
            print(f"    erste Hand {list(hs[0])}  letzte Hand {list(hs[-1])}")


def seq(path, maxn=25):
    """Zeitleiste: jede Hand-Aenderung und jeder Elixir-Abfall, beide Spieler"""
    ticks = [json.loads(l) for l in open(path, encoding="utf-8", errors="ignore") if l.strip()]
    print(f"\n=== Zeitleiste {path} (erste {maxn} Ereignisse)")
    prev_h, prev_e, n = {}, {}, 0
    t0 = ticks[0]["t"]
    for tk in ticks:
        elx = tk.get("elx") or []
        for p in range(len(elx)):
            h = player_hand(tk, p)
            h = tuple(h) if h else None
            if p in prev_e and elx[p] is not None and prev_e[p] is not None and 0 <= elx[p] < prev_e[p]:
                print(f"  {(tk['t']-t0)/1000:7.1f}s  P{p} Elixir {prev_e[p]} -> {elx[p]}")
                n += 1
            if h is not None and prev_h.get(p) is not None and h != prev_h[p]:
                print(f"  {(tk['t']-t0)/1000:7.1f}s  P{p} Hand  {[nm(c) for c in prev_h[p]]}  ->  {[nm(c) for c in h]}")
                n += 1
            if h is not None:
                prev_h[p] = h
            prev_e[p] = elx[p]
        if n >= maxn:
            break


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    paths = sorted({p for g in args for p in glob.glob(g)})
    if "--seq" in sys.argv:
        for p in paths:
            seq(p)
        return
    for p in paths:
        show(p)
    eps = split_episodes(load_ticks(paths))
    norms = learn_norms(eps)
    print(f"\n=== Episoden gesamt: {len(eps)}  (Positions-Layouts: {len(norms)})")
    for k, ep in enumerate(eps):
        tr = GameTracker(norms)
        for tk in ep:
            tr.update(tk)
        pls = tr.plays
        with_card = sum(1 for p in pls if p["card"] is not None)
        with_pos = sum(1 for p in pls if p["first_yx"] is not None)
        _, res = tr.outcome(0)
        print(f"  Episode {k}: {len(ep)} Ticks ({(ep[-1]['t'] - ep[0]['t']) / 1000:.0f} s), Tuerme {len(tr.towers)} "
              f"(Seiten {'klar' if tr.tower_side else 'unklar'}), Laufrichtung {tr.dirs or 'unklar'}, "
              f"Zuege {len(pls)} (mit Karte {with_card}, mit Position {with_pos}), "
              f"Kronen {tr.crowns(0)}:{tr.crowns(1)}, Tempo {tr.mult():.0f}x")


if __name__ == "__main__":
    main()
