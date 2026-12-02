#!/usr/bin/env python3
# hp_tabelle.py -- Max-HP -> Karte, GEMESSEN aus den eigenen Aufnahmen (keine erfundenen Werte).
#
#   python hp_tabelle.py "C:\crbot\crbot_data\*.jsonl" "C:\crbot\selbst\*.jsonl" -o einheiten_hp.json
#
# Quelle: jeder Zug mit bekannter Karte (Hand-Wechsel aus dem Speicher, eigene Matches und Replays)
# und die Einheiten, die der Tracker diesem Zug zugeordnet hat. Gezaehlt wird je Max-HP, welche Karte
# sie gebracht hat. In die Tabelle kommt eine Max-HP nur, wenn sie
#   - mindestens MIN_N mal gesehen wurde und
#   - zu mindestens MIN_SHARE zu EINER Karte gehoerte (sonst mehrdeutig, z.B. zwei Karten mit gleicher HP).
# v2: Anteil relativ zu den Zuegen JE KARTE (siehe MIN_NORM/DOMINANCE).
# Max-HP haengt vom Karten-Level ab: Gegner-Karten auf anderem Level stehen nur drin, wenn sie in
# Replays/Matches mit lesbarer Gegner-Hand vorkamen. Zauber werden nicht gezaehlt (bringen keine Einheit).
import sys, json, glob, argparse
from collections import Counter, defaultdict

from build_dataset import load_ticks, split_episodes, learn_norms, usable, own_of
from tracker import GameTracker, card_role
from cards import CARDS
import knowledge as KN

MIN_N = 3          # mindestens so viele Zuege mit dieser Max-HP
MIN_NORM = 0.15    # in mindestens 15 % ALLER Zuege dieser Karte kommt die Max-HP vor
DOMINANCE = 3.0    # und mindestens 3x so oft (relativ) wie bei der naechstbesten Karte
# v2: relativ zur Zahl der Zuege je Karte gezaehlt. Haeufige Karten (Skeletons ~2500 Zuege) sammelten
#     sonst fremde Einheiten ein (Tuerme 4858, Gegner-Truppen) und bekamen deren Max-HP zugeschrieben.


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("logs", nargs="+")
    ap.add_argument("-o", "--out", default="einheiten_hp.json")
    args = ap.parse_args()
    paths = sorted({p for g in args.logs for p in glob.glob(g)})
    eps = [e for e in split_episodes(load_ticks(paths)) if usable(e)]
    if not eps:
        sys.exit("keine Episoden gefunden")
    norms = learn_norms(eps)
    votes = defaultdict(Counter)                  # mh -> Counter(card): Zuege, in denen die Max-HP vorkam
    plays_of = Counter()                          # card -> Zahl der Zuege
    n_plays = 0
    opp_units = []                                # (Max-HP, Turm-Verhaeltnis eigener/gegnerischer Koenig)
    n_own_eps = n_ratio_eps = 0
    for ep in eps:
        tr = GameTracker(norms)
        own = own_of(ep)
        seen_b = set()
        for tk in ep:
            tr.update(tk)
            if own is None:
                continue
            for u in tr.units.values():
                if u.owner == 1 - own and u.b not in seen_b and (u.play is None or u.play.get("card") is None):
                    seen_b.add(u.b)
                    opp_units.append(u.mh)
        ratio = None
        if own is not None:
            n_own_eps += 1
            ko, kg = tr.towers_of(own).get("K"), tr.towers_of(1 - own).get("K")
            if ko and kg and tr.tower_mh.get(kg):
                ratio = tr.tower_mh[ko] / tr.tower_mh[kg]
        if ratio is not None:
            n_ratio_eps += 1
            opp_units[len(opp_units) - len(seen_b):] = [(m, ratio) for m in opp_units[len(opp_units) - len(seen_b):]]
        else:
            del opp_units[len(opp_units) - len(seen_b):]
        for pl in tr.plays:
            cid = pl.get("card")
            mhs = pl.get("mhs") or []
            if cid is None or cid not in CARDS or card_role(cid) == "spell" or not mhs:
                continue
            n_exp = KN.COUNT.get(CARDS[cid][0], 1)
            if len(mhs) > n_exp + (1 if n_exp >= 3 else 0):
                continue                          # mehr Einheiten als die Karte bringt -> Fremde dabei
            n_plays += 1
            plays_of[cid] += 1
            for mh in {int(m) for m in mhs if m}:   # je Zug einmal (Archers = 2 Einheiten, 1 Stimme)
                votes[mh][cid] += 1
    table, ambig = {}, []
    for mh, c in sorted(votes.items()):
        norm = sorted(((c[k] / plays_of[k], k) for k in c), reverse=True)
        (n1, c1) = norm[0]
        n2, c2 = norm[1] if len(norm) > 1 else (0.0, None)
        if c[c1] < MIN_N or n1 < MIN_NORM:
            continue                              # Einzelfaelle/fremde Einheiten
        if n2 * DOMINANCE > n1:
            ambig.append((mh, [(CARDS[k][0], c[k], v) for v, k in norm[:3]]))
            continue
        table[str(mh)] = {"card": int(c1), "name": CARDS[c1][0], "n": int(c[c1]),
                          "share_of_card_plays": round(n1, 3)}
    json.dump({"source": "hp_tabelle.py v2", "episodes": len(eps), "plays": n_plays, "mh": table},
              open(args.out, "w", encoding="utf-8"), indent=1)
    print(f"{len(eps)} Episoden, {n_plays} Zuege mit Karte + Einheiten -> {len(table)} Max-HP-Werte in der Tabelle")
    print("Tabelle (Karte: Max-HP, in wie viel % ihrer Zuege):")
    by = defaultdict(list)
    for mh, v in table.items():
        by[v["name"]].append((int(mh), v["share_of_card_plays"]))
    for name in sorted(by):
        print(f"   {name:<18} " + ", ".join(f"{mh} ({100 * sh:.0f} %)" for mh, sh in sorted(by[name])))
    if ambig:
        print("mehrdeutig (zwei Karten mit gleicher Max-HP), NICHT in der Tabelle:")
        for mh, top in ambig:
            print(f"   maxHP {mh}: " + ", ".join(f"{nm} {n}x ({100 * v:.0f} % ihrer Zuege)" for nm, n, v in top))
    missing = [k for k, n in plays_of.most_common() if n >= 10 and CARDS[k][0] not in by]
    if missing:
        print("Karten mit >= 10 Zuegen OHNE Eintrag (haeufigste Max-HP bei ihren Zuegen):")
        for k in missing:
            cand = sorted(((votes[m][k], m) for m in votes if votes[m][k]), reverse=True)[:3]
            print(f"   {CARDS[k][0]:<18} {plays_of[k]} Zuege: " +
                  ", ".join(f"{m} ({100 * n / plays_of[k]:.0f} %)" for n, m in cand))
    # Diagnose (aendert die Tabelle NICHT): passen Gegner-Einheiten, skaliert mit dem Turm-Verhaeltnis
    # (eigener / gegnerischer Koenigsturm = Level-Unterschied), auf eigene Tabellen-Werte?
    # Annahme dahinter: Karten skalieren pro Level wie Tuerme. Vergleich mit falschem Faktor = Zufallsniveau.
    print(f"Diagnose Gegner-Level: {len(eps)} Episoden, mit eigenem Spieler {n_own_eps}, "
          f"mit Turm-Verhaeltnis {n_ratio_eps}, Gegner-Einheiten ohne Karte {len(opp_units)}")
    if opp_units and table:
        vals = sorted(int(k) for k in table)

        def hits(f):
            n = 0
            for mh, r in opp_units:
                x = mh * r * f
                if any(abs(x - v) <= 0.015 * v for v in vals):
                    n += 1
            return n
        rs = sorted(r for _, r in opp_units)
        h1, h0 = hits(1.0), (hits(1.3) + hits(0.77)) / 2
        print(f"Gegner-Einheiten ohne Karte: {len(opp_units)}, Turm-Verhaeltnis Median {rs[len(rs) // 2]:.3f}")
        print(f"   skaliert passend zur Tabelle (+-1.5 %): {h1}  |  mit falschem Faktor (Zufall): {h0:.0f}")
        print("   -> deutlich mehr als Zufall = Skalieren ueber die Tuerme funktioniert" if h1 > 3 * max(1, h0)
              else "   -> nicht deutlich ueber Zufall = Skalieren ueber die Tuerme taugt so nicht")
    print(f"-> {args.out}")


if __name__ == "__main__":
    main()