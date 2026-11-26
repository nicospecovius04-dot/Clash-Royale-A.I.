#!/usr/bin/env python3
# selftest.py -- erzeugt kuenstliche Matches im EXAKTEN collect-Format und
# jagt die ganze Pipeline durch (build_dataset -> train_bc -> Policy).
# Zweck: pruefen, dass alles auf deinem PC laeuft, BEVOR echte Daten kommen.
#
#   python selftest.py
#
# Die Fake-Spieler folgen festen Regeln (Bedrohung abwehren, bei 10 Elixir
# pushen) -- ein gesundes Training muss diese Regeln deutlich ueber Zufall
# nachlernen. Das ist KEIN Beweis fuer echte Spielstaerke, nur fuer die Mechanik.
import json, random, subprocess, sys, os
from cards import CARDS

R = random.Random(1)
DECK_OWN = [26000000, 26000001, 26000014, 26000003, 28000001, 26000010, 26000018, 27000000]
DECK_OPP = [26000011, 26000005, 26000017, 26000021, 28000000, 26000002, 26000013, 26000030]


def raw_from_own(y, x, p):
    return (y * 36, x * 18) if p == 0 else ((1 - y) * 36, (1 - x) * 18)


def sim_match(f, t0, own_flag, decks, hand_visible, ticks=900, both_hands=False):
    towers = [("a%05x" % (i * 0x80), mh) for i, mh in enumerate([4824, 3052, 3052, 4824, 3052, 3052])]
    q = [list(decks[0]), list(decks[1])]
    thp = [mh for _, mh in towers]
    elx = [5, 5]
    units, nb = [], 0x100000
    for k in range(ticks):
        for p in (0, 1):
            if k % 14 == 0 and elx[p] < 10:
                elx[p] += 1
        for p in (0, 1):
            if R.random() < 0.1:
                continue
            hand = q[p][:4]
            # Bedrohung: gegnerische Einheit nahe der eigenen Grundlinie (eigene Perspektive)
            threat = None
            for u in units:
                if u["p"] != p and u["age"] >= 4:
                    yo = u["y"] / 36 if p == 0 else 1 - u["y"] / 36
                    if yo < 0.35:
                        threat = u
                        break
            pick, place = None, None
            if threat is not None:
                defs = [c for c in hand if CARDS[c][2] in ("dps", "ranged", "swarm", "building")
                        and CARDS[c][1] <= elx[p]]
                if defs:
                    pick = min(defs, key=lambda c: CARDS[c][1])
                    xo = threat["x"] / 18 if p == 0 else 1 - threat["x"] / 18
                    place = (0.25, xo)
            elif elx[p] == 10:
                aff = [c for c in hand if CARDS[c][1] <= 10]
                pick = max(aff, key=lambda c: CARDS[c][1])
                place = (0.08, 0.2) if CARDS[pick][2] != "spell" else (0.85, 0.2)
            if pick is None:
                continue
            elx[p] -= CARDS[pick][1]
            q[p].remove(pick); q[p].append(pick)
            if CARDS[pick][2] != "spell":
                y, x = raw_from_own(place[0], place[1], p)
                units.append({"b": "%x" % nb, "p": p, "id": pick, "y": y, "x": x, "age": 0,
                              "mh": CARDS[pick][1] * 400 + 150,
                              "mem": R.random() < 0.8})   # crmem findet die Karte meist im Speicher
                nb += 0x200
        # Kampf: gegnerische Einheiten nah beieinander schaden sich (billige Konter wirken)
        for u in units:
            u.setdefault("hp", u["mh"])
        for u in units:
            for v in units:
                if u["p"] != v["p"] and abs(u["y"] - v["y"]) < 3 and abs(u["x"] - v["x"]) < 6:
                    role = CARDS[v["id"]][2]
                    dmg = 60 if role in ("swarm", "dps") else 25
                    u["hp"] -= dmg
        # Turmschaden: Einheit am gegnerischen Ende trifft dessen Prinzessinnenturm
        for u in units:
            if (u["p"] == 0 and u["y"] > 33) or (u["p"] == 1 and u["y"] < 3):
                ti = 4 if u["p"] == 0 else 1          # Tuerme 0-2 gehoeren P0, 3-5 P1
                thp[ti] = max(0, thp[ti] - 4)
                u["hp"] -= 0.08 * u["mh"]             # der Turm schiesst zurueck
        ents = [{"b": b, "hp": thp[k], "mh": mh, "c70": 0, "cf0": 0, "nm": ""}
                for k, (b, mh) in enumerate(towers) if thp[k] > 0]
        alive = []
        for u in units:
            u["age"] += 1
            if not ((u["p"] == 0 and u["y"] > 33) or (u["p"] == 1 and u["y"] < 3)):
                u["y"] += 0.45 if u["p"] == 0 else -0.45
            if u["age"] > 150 or u["hp"] <= 0 or not (0 <= u["y"] <= 36):
                continue
            alive.append(u)
            e = {"b": u["b"], "hp": max(1, u["hp"]), "mh": u["mh"],
                 "c70": 1000 + u["id"] % 1000, "cf0": 7, "nm": "Unit%d" % (u["id"] % 100)}
            if u["mem"]:
                e.update({"cid": u["id"], "cn": CARDS[u["id"]][0]})
            if u["age"] >= 4:   # collect lockt die Position nach ~4 Ticks Bewegung
                e.update({"pos": [round(u["x"], 3), round(u["y"], 3), round(R.random() * 5, 3)],
                          "pc": 777, "po": 128, "d": 1 if u["p"] == 0 else -1})
            ents.append(e)
        units = alive
        tick = {"t": t0 + k * 200, "own": own_flag, "elx": list(elx),
                "hand": q[0][:4] if hand_visible else None, "ents": ents}
        if both_hands:                       # Replay mit crmem v29+: beide Haende lesbar
            tick["hands"] = [q[0][:4], q[1][:4]]
        elif hand_visible:
            tick["hands"] = [q[0][:4]]
        f.write(json.dumps(tick) + "\n")
    return t0 + ticks * 200 + 8000


def main():
    os.makedirs("selftest_data", exist_ok=True)
    with open("selftest_data/own.jsonl", "w") as f:          # eigene Matches: Hand lesbar
        t = 0
        for _ in range(6):
            t = sim_match(f, t, 0, (DECK_OWN, DECK_OPP), True)
    with open("selftest_data/replay.jsonl", "w") as f:       # Replays: beide Haende (neu) bzw. keine (alt)
        t = 0
        mixed = DECK_OWN[:5] + DECK_OPP[:3]
        for k in range(6):                                    # halb mit, halb ohne "hands"
            t = sim_match(f, t, -1, (mixed, DECK_OWN), False, both_hands=(k % 2 == 0))
    py = sys.executable
    for cmd in ([py, "kartenwerte.py", "selftest_data/*.jsonl", "-o", "selftest_data/kartenwerte.json"],
                [py, "build_dataset.py", "selftest_data/*.jsonl", "-o", "selftest_data/ds",
                 "--kartenwerte", "selftest_data/kartenwerte.json"],
                [py, "train_bc.py", "selftest_data/ds", "-o", "selftest_data/model", "--epochs", "30", "--fresh"]):
        print("\n$", " ".join(cmd))
        r = subprocess.run(cmd)
        if r.returncode:
            sys.exit("FEHLER")
    # Policy laden + wie live entscheiden (GameTracker -> Merkmale -> Modell)
    import numpy as np
    from model import Policy
    from tracker import GameTracker
    from features import featurize, slot_info, placement_mask, cell_center
    pol = Policy("selftest_data/model")
    tr = GameTracker(pol.meta["norms"], pol.meta.get("mh_card"))
    for ln in list(open("selftest_data/own.jsonl"))[:300]:
        tr.update(json.loads(ln))
    x = featurize(tr, 0)
    hand, sf, legal = slot_info(tr, 0)
    pp, ps, z, h2, v = pol.decide(x, sf, hand, legal)
    k = int(np.argmax(ps))
    pc = pol.place(h2, z[k], placement_mask(tr, 0, hand[k]))
    print(f"\nPolicy-Check: p(spielen)={pp[1]:.2f}, Karte={hand[k]}, Zelle={cell_center(int(np.argmax(pc)))}, Wert={v:+.2f}")
    if not np.isfinite(x).all() or not np.isfinite(v):
        sys.exit("FEHLER: ungueltige Werte")
    profi_check(pol)
    print("SELBSTTEST OK")


def profi_check(pol):
    """feste Spielsituationen -> was waehlt die Profi-Entscheidung? (nur Anzeige)"""
    import numpy as np
    import tactics, knowledge as KN
    from tracker import GameTracker, Unit
    from features import featurize, slot_info, cell_center
    ID = {v[0]: k for k, v in CARDS.items()}

    def scen(name, hand, enemies, elx=(7, 7)):
        tr = GameTracker(pol.meta["norms"]); tr.t0 = 0; tr.t = 60000; tr.n = 300
        tr.dirs = {0: 1, 1: -1}
        tr.elx_read = [elx[0], elx[1]]
        tr.hand[0] = [ID[h] for h in hand]; tr.deck[0] = list(tr.hand[0])
        for i, (cn, y, x) in enumerate(enemies):
            n = KN.COUNT.get(cn, 1)
            for j in range(n):
                u = Unit("e%d_%d" % (i, j), 500, 50000); u.owner = 1; u.card = ID[cn]
                u.value = CARDS[ID[cn]][1] / n
                u.yx = (y + 0.01 * (j % 3), x + 0.01 * (j // 3)); tr.units[u.b] = u
        x = featurize(tr, 0); h, sf, legal = slot_info(tr, 0)
        pp, ps, z, h2, v = pol.decide(x, sf, h, legal)
        want, ch = tactics.decide(tr, 0, pol, x, h, legal, ps, z, h2, v, 0.01, np.random.default_rng(0), True, 0.0)
        if ch:
            cy, cx = cell_center(ch["cell"])
            print(f"   {name:<30} -> {hand[ch['k']]:<14} y={cy:.2f} x={cx:.2f}  [{ch['reason']} / {ch['src']}]")
        else:
            print(f"   {name:<30} -> warten")
    print("\nProfi-Check (feste Situationen, Gegner-Einheiten in eigener Sicht):")
    scen("Minion Horde vor Turm (links)", ["Arrows", "Knight", "Giant", "Hog Rider"], [("Minion Horde", 0.25, 0.25)])
    scen("Balloon kommt (links)", ["Musketeer", "Knight", "Valkyrie", "Hog Rider"], [("Balloon", 0.3, 0.25)])
    scen("Hog Rider kommt (links)", ["Cannon", "Hog Rider", "Fireball", "Ice Spirit"], [("Hog Rider", 0.35, 0.25)])
    scen("Skeleton Army (rechts)", ["Valkyrie", "Knight", "Hog Rider", "Mini P.E.K.K.A"], [("Skeleton Army", 0.2, 0.75)])
    scen("Wizard+Musketeer hinten", ["Fireball", "Knight", "Hog Rider", "Cannon"],
         [("Wizard", 0.7, 0.3), ("Musketeer", 0.72, 0.33)])
    scen("Gegner 9.5 Elixier, ruhig", ["Hog Rider", "Knight", "Arrows", "Cannon"], [], elx=(5, 9.5))


if __name__ == "__main__":
    main()
