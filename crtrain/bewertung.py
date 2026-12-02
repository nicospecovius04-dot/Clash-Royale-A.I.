#!/usr/bin/env python3
# bewertung.py -- feste Messung: wie gut ist welches Modell wirklich?
# Liest ergebnisse.csv (play.py schreibt pro gewertetem Match eine Zeile) und messung.json.
#
#   python bewertung.py              alle Modelle, neuestes unten
#   python bewertung.py --letzte 20  nur die letzten 20 Matches je Modell
import os, sys, csv, json, math, argparse
from collections import OrderedDict

HERE = os.path.dirname(os.path.abspath(__file__))


def wilson(w, n, z=1.96):
    """95-%-Bereich der Siegquote (bei wenigen Matches ist eine Quote allein wenig wert)"""
    if n == 0:
        return 0.0, 0.0
    p = w / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return max(0.0, c - h), min(1.0, c + h)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--datei", default=os.path.join(HERE, "ergebnisse.csv"))
    ap.add_argument("--letzte", type=int, default=0, help="nur die letzten N Matches je Modell")
    a = ap.parse_args()
    if not os.path.exists(a.datei):
        sys.exit(f"{a.datei} fehlt -- erst Matches mit play.py --live --auto spielen")
    rows = list(csv.DictReader(open(a.datei, encoding="utf-8"), delimiter=";"))
    by = OrderedDict()
    for r in rows:
        by.setdefault(r["modell"], []).append(r)
    print(f"{'Modell':22s} {'Matches':>7s} {'S/U/N':>10s} {'Sieg %':>7s} {'95%-Bereich':>13s} "
          f"{'Kronen +/-':>10s} {'Bilanz':>7s} {'Zuege':>6s}")
    for mid, rs in by.items():
        if a.letzte:
            rs = rs[-a.letzte:]
        n = len(rs)
        w = sum(1 for r in rs if r["ergebnis"] == "1")
        l = sum(1 for r in rs if r["ergebnis"] == "-1")
        d = n - w - l
        lo, hi = wilson(w, n)
        cr = sum(int(r["kronen_wir"]) - int(r["kronen_gegner"]) for r in rs) / n
        bi = sum(float(r["bilanz"]) for r in rs) / n
        zu = sum(int(r["zuege"]) for r in rs) / n
        print(f"{mid[:22]:22s} {n:7d} {f'{w}/{d}/{l}':>10s} {100 * w / n:6.0f}% "
              f"{f'{100 * lo:.0f}-{100 * hi:.0f}%':>13s} {cr:+10.2f} {bi:+7.1f} {zu:6.1f}")
    print("\nHinweis: Zwei Modelle sind erst sicher verschieden, wenn sich ihre 95%-Bereiche nicht ueberlappen.")
    try:
        m = json.load(open(os.path.join(HERE, "messung.json"), encoding="utf-8"))
        lat, ey, ex = m.get("lat", []), m.get("err_y", []), m.get("err_x", [])

        def med(v):
            v = sorted(abs(x) for x in v)
            return v[len(v) // 2] if v else float("nan")
        print(f"\nMessung: Tipp->Einheit Median {sorted(lat)[len(lat) // 2] if lat else float('nan'):.2f} s (n={len(lat)}), "
              f"Platzierung daneben y {med(ey):.3f} / x {med(ex):.3f} (Anteil des Felds, n={len(ey)})")
    except Exception:
        pass


if __name__ == "__main__":
    main()
