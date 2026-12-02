#!/usr/bin/env python3
# cid_check.py -- stimmt die Karten-ID, die crmem direkt aus dem Einheiten-Objekt liest ("cid"),
# mit der Wahrheit ueberein? Wahrheit = Karte aus dem Hand-Wechsel (eigene Zuege, Replays).
#
#   python cid_check.py "C:\crbot\selbst\self_20261202_*.jsonl"
#
# Nur Aufnahmen NACH dem Update nehmen (crmem v46), aeltere haben andere Muster.
# Ausgabe: Trefferquote gesamt und je Karte, haeufigste Verwechslungen.
# Ist die Quote hoch (>= 95 %), taugt cid als Gegner-Kartenerkennung (genauer als Max-HP:
# unabhaengig vom Level, keine Doppelten).
import sys, glob
from collections import Counter, defaultdict

from build_dataset import load_ticks, split_episodes, learn_norms, usable
from tracker import GameTracker, card_role
from cards import CARDS


def nm(c):
    return CARDS[c][0] if c in CARDS else f"#{c}"


def main():
    paths = sorted({p for g in sys.argv[1:] for p in glob.glob(g)})
    if not paths:
        sys.exit("keine Datei gefunden")
    eps = [e for e in split_episodes(load_ticks(paths)) if usable(e)]
    norms = learn_norms(eps)
    ok, bad, none = Counter(), Counter(), Counter()
    confusions = Counter()
    units_with_cid = 0
    for ep in eps:
        cid_of = {}                                   # (b, mh) -> Counter(cid) ueber die Lebenszeit
        for tk in ep:
            for e in tk.get("ents") or []:
                if e.get("cid"):
                    cid_of.setdefault((e["b"], e["mh"]), Counter())[int(e["cid"])] += 1
        tr = GameTracker(norms)
        mh_of = {}
        for tk in ep:
            for e in tk.get("ents") or []:
                mh_of[e["b"]] = e["mh"]
            tr.update(tk)
            for pl in tr.plays:
                if pl.get("_seen"):
                    continue
                if (tr.t - pl["t"]) < 3000:               # Einheiten erst zuordnen lassen
                    continue
                pl["_seen"] = True
                card = pl.get("card")
                if card is None or card_role(card) == "spell":
                    continue
                for b in pl["units"]:
                    c = cid_of.get((b, mh_of.get(b)))
                    if not c:
                        none[card] += 1
                        continue
                    units_with_cid += 1
                    got = c.most_common(1)[0][0]
                    if got == card:
                        ok[card] += 1
                    else:
                        bad[card] += 1
                        confusions[(card, got)] += 1
    tot_ok, tot_bad, tot_none = sum(ok.values()), sum(bad.values()), sum(none.values())
    n = tot_ok + tot_bad
    print(f"{len(eps)} Episoden. Einheiten aus Zuegen mit bekannter Karte: {n + tot_none} "
          f"(mit cid {n}, ohne cid {tot_none})")
    if n:
        print(f"cid richtig: {tot_ok}/{n} = {100 * tot_ok / n:.1f} %")
    print("je Karte (richtig / falsch / ohne cid):")
    for c in sorted(set(ok) | set(bad) | set(none), key=lambda k: -(ok[k] + bad[k] + none[k])):
        print(f"   {nm(c):<18} {ok[c]:5d} / {bad[c]:4d} / {none[c]:4d}")
    if confusions:
        print("haeufigste Verwechslungen (echt -> cid):")
        for (a, b), k in confusions.most_common(10):
            print(f"   {nm(a):<18} -> {nm(b):<18} {k}x")


if __name__ == "__main__":
    main()
