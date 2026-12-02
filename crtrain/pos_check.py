#!/usr/bin/env python3
# pos_check.py -- wie genau sind die Positionen? Vergleich: wohin der Bot getippt hat ("act" in den
# eigenen Aufnahmen) <-> wo der Tracker die eigene Einheit danach zuerst gesehen hat.
#
#   python pos_check.py "C:\crbot\selbst\self_*.jsonl"
#
# Ausgabe: Abweichung in y (Laenge) und x (Breite) in Feld-Anteilen und Zellen, Anteil der Einheiten,
# die ueberhaupt eine Position bekommen. Zauber zaehlen nicht (keine Einheit).
import sys, glob

import numpy as np

from build_dataset import load_ticks, split_episodes, learn_norms, usable, own_of
from tracker import GameTracker, persp, card_role
from features import cell_center, X_BINS, Y_BINS


def main():
    paths = sorted({p for g in sys.argv[1:] for p in glob.glob(g)})
    eps = [e for e in split_episodes(load_ticks(paths)) if usable(e)]
    norms = learn_norms(eps)
    dy, dx, dxm, dirs_seen = [], [], [], []
    n_play = n_pos = 0
    n_units = n_units_pos = 0
    for ep in eps:
        own = own_of(ep)
        if own is None:
            continue
        acts = [(tk["t"], tk["act"]) for tk in ep if tk.get("act") and tk["act"].get("p") == own]
        tr = GameTracker(norms)
        tr.own = own
        seen_units = {}
        for tk in ep:
            tr.update(tk)
            for u in tr.units.values():
                seen_units[u.b] = seen_units.get(u.b, False) or (u.yx is not None)
        if own not in tr.dirs:
            continue
        dirs_seen.append(tr.dirs[own])
        for pl in tr.plays:
            if pl["p"] != own or pl["card"] is None or card_role(pl["card"]) == "spell":
                continue
            a = next((a for t, a in reversed(acts) if 0 <= pl["t"] - t <= 3000 and a.get("card") == pl["card"]), None)
            if a is None or a.get("cell") is None:
                continue
            n_play += 1
            if pl["first_yx"] is None:
                continue
            n_pos += 1
            y, x = persp(pl["first_yx"], tr.dirs[own])
            cy, cx = cell_center(int(a["cell"]))
            dy.append(y - cy); dx.append(x - cx); dxm.append((1 - x) - cx)
        n_units += len(seen_units); n_units_pos += sum(seen_units.values())
    print(f"{len(eps)} Episoden. Einheiten mit Position: {n_units_pos}/{n_units} "
          f"({100 * n_units_pos / max(1, n_units):.0f} %)")
    print(f"eigene Zuege mit Tipp-Ziel: {n_play}, davon mit gesehener Position: {n_pos}")
    if not dy:
        print("keine Vergleiche moeglich (Aufnahmen mit 'act' noetig = vom Bot gespielte Matches)")
        return
    dy, dx, dxm = np.abs(np.asarray(dy)), np.abs(np.asarray(dx)), np.abs(np.asarray(dxm))
    print(f"eigene Laufrichtung je Episode: {dirs_seen}")
    print(f"x gespiegelt angenommen (1 - x): Median {np.median(dxm):.3f}, 90 % unter {np.percentile(dxm, 90):.3f}")
    cell_y, cell_x = 1.0 / Y_BINS, 1.0 / X_BINS
    print(f"Abweichung y (Laenge): Median {np.median(dy):.3f}, 90 % unter {np.percentile(dy, 90):.3f}  "
          f"(1 Zelle = {cell_y:.3f})")
    print(f"Abweichung x (Breite): Median {np.median(dx):.3f}, 90 % unter {np.percentile(dx, 90):.3f}  "
          f"(1 Zelle = {cell_x:.3f})")
    ok1 = np.mean((dy <= cell_y) & (dx <= cell_x))
    print(f"innerhalb 1 Zelle (beide Achsen): {100 * ok1:.0f} %")


if __name__ == "__main__":
    main()
