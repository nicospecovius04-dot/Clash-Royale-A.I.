#!/usr/bin/env python3
# tp_check.py -- prueft die direkte Position "tp" (crmem v46h) an neuen Aufnahmen:
#   - wo stehen die Tuerme (sollten symmetrisch liegen: 2 Koenige in der Mitte, 4 Prinzessinnen seitlich)
#   - welcher Wertebereich kommt bei Einheiten vor (Feldgroesse fuer tracker.ARENA_X / ARENA_Y)
#   - wie viele Einheiten haben eine Position, wie viele eine Laufrichtung
#
#   python tp_check.py "C:\crbot\selbst\self_20261202_12*.jsonl"
import sys, glob, json
from collections import defaultdict


def main():
    paths = sorted({p for g in sys.argv[1:] for p in glob.glob(g)})
    if not paths:
        sys.exit("keine Datei gefunden")
    n_e = n_tp = n_td = 0
    xs, ys = [], []
    towers = defaultdict(list)
    for p in paths:
        for ln in open(p, encoding="utf-8", errors="ignore"):
            if not ln.startswith("{"):
                continue
            tk = json.loads(ln)
            for e in tk.get("ents") or []:
                n_e += 1
                tp = e.get("tp")
                if not tp:
                    continue
                n_tp += 1
                n_td += 1 if e.get("td") else 0
                if e["mh"] >= 1500 and e["hp"] == e["mh"]:
                    towers[(p, e["b"], e["mh"])].append(tuple(tp))
                xs.append(tp[0]); ys.append(tp[1])
    print(f"{len(paths)} Dateien: Einheiten-Eintraege {n_e}, mit Position {n_tp} ({100 * n_tp / max(1, n_e):.0f} %), "
          f"mit Laufrichtung {n_td}")
    if xs:
        xs.sort(); ys.sort()
        q = lambda a, f: a[int(f * (len(a) - 1))]
        print(f"x: min {xs[0]}  1% {q(xs, .01)}  99% {q(xs, .99)}  max {xs[-1]}")
        print(f"y: min {ys[0]}  1% {q(ys, .01)}  99% {q(ys, .99)}  max {ys[-1]}")
    print("unbewegte Objekte mit voller HP >= 1500 (Tuerme), Position (x, y):")
    seen = set()
    for (p, b, mh), v in sorted(towers.items(), key=lambda kv: (kv[0][0], -kv[0][2])):
        if len(set(v)) != 1 or len(v) < 20:
            continue                                  # bewegt sich oder nur kurz da -> kein Turm
        key = (p, mh, v[0])
        if key in seen:
            continue
        seen.add(key)
        print(f"   {p.split(chr(92))[-1].split('/')[-1]}  maxHP {mh:5d}  ({v[0][0]}, {v[0][1]})")


if __name__ == "__main__":
    main()
