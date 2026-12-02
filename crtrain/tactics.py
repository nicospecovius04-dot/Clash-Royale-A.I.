# tactics.py -- Profi-Entscheidung live: Netz-Vorschlaege + Suche ueber Kandidaten-Zuege +
# Profi-Regeln. Wird von play.py pro Tick aufgerufen, sobald der Bot spielbereit ist.
#
# Ablauf je Tick:
#   1. Regeln, die das Spielen erzwingen oder verbieten:
#        Zauber mit Wert (trifft mehr Elixier, als er kostet, oder holt einen Turm)
#        Verteidigung (gegnerische Einheit nahe an unserem Turm)
#        Bestrafen (Gegner hat kaum Elixier, wir viel) -- nur wenn sein Elixier GELESEN ist
#        nicht lecken (10 Elixier)
#        zurueckhalten (Gegner hat deutlich mehr Elixier und es brennt nichts)
#   2. Kandidaten erzeugen: je spielbarer Karte die besten Zellen des Netzes + Profi-Zellen
#      (vor die Bedrohung, Gebaeude in die Mitte, hinter den Koenig, an die Bruecke der
#      schwaecheren Turmseite, beste Zauber-Zelle)
#   3. Jeden Kandidaten bewerten:
#        Netz-Wahrscheinlichkeit (Karte + Zelle)
#      + Zugbewerter (Q - V: "was bringt genau dieser Zug gegenueber der Lage?")
#      + Profi-Bonus (Konter, positiver Tausch, Gegner-Konter im Zyklus ...)
#      Gewichte: Zugbewerter nur so stark, wie er sich in der Pruefung bewaehrt hat;
#      Profi-Bonus wird mit wachsender eigener Erfahrung schwaecher (min. 30 %).
#   4. Auswahl: lernend = zufaellig nach Bewertung (+ Erkunden), --greedy = die beste.
#
# v2 (2026-12-02): Vorhalt. play.py setzt LEAD = gemessene Verzoegerung Tipp -> Einheit erscheint.
#   Abwehr bekommt den Kandidaten "abfangen" (wo die Bedrohung steht, wenn unsere Truppe fertig ist),
#   Zauber zielen auf die Position nach LEAD (+ Flugzeit, falls in SPELL_FLIGHT_S eingetragen).
#   LEAD = 0 -> Verhalten wie vorher.
import math
import numpy as np

import knowledge as KN
from features import placement_mask, cell_center, cell_of, action_feats, N_CELLS, spell_best
from tracker import card_cost, card_role

import sim as SIM
import tuning

PUNISH_OPP_MAX = 3.0      # Gegner-Elixier hoechstens
PUNISH_OWN_MIN = 6.0
DEBUG = False
SIM_TOP = 8               # so viele beste Kandidaten rechnet der Simulator nach
P = {k: v[0] for k, v in tuning.PARAMS.items()}    # aktuelle Regel-Werte (play.py setzt sie je Match)
KW = None                 # gemessene Kartenwerte (play.py laedt kartenwerte.json)
LEAD = 0.0                # s: gemessene Verzoegerung Tipp -> Einheit (play.py setzt sie live; 0 = aus)
# Flugzeit je Zauber (Name -> Sekunden), zusaetzlich zu LEAD. NICHT gemessen -> bewusst leer.
# Messen: Zauber auf eine laufende Einheit, im collect-Log die Zeit vom Tipp bis zum HP-Abfall ablesen.
SPELL_FLIGHT_S = {}


def spell_lead(cid):
    return LEAD + SPELL_FLIGHT_S.get(KN.name_of(cid), 0.0) if LEAD > 0 else 0.0


def _clampcell(y, x, mask):
    c = cell_of(max(0.0, min(0.999, y)), max(0.0, min(0.999, x)))
    if mask[c]:
        return c
    # naechste erlaubte Zelle
    best, bd = None, 1e9
    for k in np.where(mask)[0]:
        cy, cx = cell_center(k)
        d = (cy - y) ** 2 * 3.2 + (cx - x) ** 2
        if d < bd:
            best, bd = int(k), d
    return best


def weaker_lane_x(tr, p):
    """x der Bruecke vor dem schwaecheren gegnerischen Prinzessinnenturm (aus Sicht von p)"""
    tw = tr.towers_of(1 - p)
    left = tr.tower_frac(tw.get("L")) <= tr.tower_frac(tw.get("R"))   # v4h: L/R = Bildschirm-Seite
    return 0.22 if left else 0.78


def candidates(tr, p, cid, pc, mask, thr, top=5):
    """-> {zelle: herkunft}"""
    out = {}
    if pc is not None:
        for c in np.argsort(-np.where(mask, pc, -1))[:top]:
            if mask[c]:
                out[int(c)] = "netz"
    t = KN.T(cid)
    role = card_role(cid)
    building_card = cid // 1000000 == 27            # physisch ein Gebaeude (stationaer)
    siege = building_card and role == "wincon"      # X-Bow/Moerser: Gebaeude-Wincon, muss NACH VORNE
    if t["spell"]:
        c, val, _ = spell_best(tr, p, cid)
        if c is not None:
            out[int(c)] = "zauber"
        if LEAD > 0:                                   # v2: dort, wo die Einheiten beim Einschlag stehen
            c2, val2, _ = KN.best_spell_cell(tr, p, cid, mask, cell_center, N_CELLS, spell_lead(cid))
            if c2 is not None:
                out.setdefault(int(c2), "vorhalt")
        return out
    if thr:
        u, ty, tx, val = thr[0]
        c = _clampcell(ty - 0.08, tx, mask)            # vor die Bedrohung, Richtung eigener Turm
        if c is not None:
            out.setdefault(c, "abwehr")
        if t["building"]:
            c = _clampcell(0.22, 0.5, mask)            # Gebaeude in die Mitte: zieht Gebaeude-Jaeger
            if c is not None:
                out.setdefault(c, "abwehr")
        c = _clampcell(max(0.03, ty - 0.18), tx, mask)  # etwas weiter hinten (Fernkaempfer)
        if c is not None:
            out.setdefault(c, "abwehr")
        if LEAD > 0:                                    # v2: wo die Bedrohung steht, wenn unsere Truppe fertig ist
            ya = tr.yx_ahead(u, p, LEAD + SIM.DEPLOY_S)
            if ya is not None and u.v is not None:
                c = _clampcell(max(0.03, ya[0] - 0.05), ya[1], mask)
                if c is not None:
                    out.setdefault(c, "abfangen")
    else:
        if siege:                                       # Belagerungsgebaeude: vorne in Turm-Reichweite, NICHT hinten
            lxs = weaker_lane_x(tr, p)
            for yy, xx in ((0.36, lxs), (0.33, 0.5)):
                c = _clampcell(yy, xx, mask)
                if c is not None:
                    out.setdefault(c, "belagerung")
        elif (role in ("tank", "wincon") or t["bldg"]) and not building_card:
            for xx in (0.5, 0.22, 0.78):
                c = _clampcell(0.02, xx, mask)          # hinten anfangen (Push aufbauen)
                if c is not None:
                    out.setdefault(c, "hinten")
        lx = weaker_lane_x(tr, p)
        if role != "building":                          # Abwehrgebaeude gehoeren nicht an die Bruecke
            c = _clampcell(0.40, lx, mask)              # Bruecke, schwaechere Seite
            if c is not None:
                out.setdefault(c, "bruecke")
            # Tasche (nach zerstoertem Turm) - wenn erlaubt
            c = cell_of(0.55, lx)
            if mask[c]:
                out.setdefault(c, "tasche")
        else:
            c = _clampcell(0.22, 0.5, mask)             # Gebaeude ohne Bedrohung: Mitte, vor dem Koenig
            if c is not None:
                out.setdefault(c, "mitte")
        # Unterstuetzung hinter eigenem Push
        own_units = [tr.yx_of(u, p) for u in tr.units.values() if u.owner == p]
        own_units = [yx for yx in own_units if yx is not None and yx[0] < 0.5]
        if own_units:
            yx = max(own_units, key=lambda q: q[0])
            c = _clampcell(yx[0] - 0.1, yx[1], mask)
            if c is not None:
                out.setdefault(c, "dahinter")
    return out


def pro_bonus(tr, p, cid, cell, thr, elixir, e_opp, src):
    """Profi-Regelwissen als Bonus in 'Elixier-aehnlichen' Einheiten"""
    t = KN.T(cid)
    role = card_role(cid)
    cost = card_cost(cid) or 4
    y, x = cell_center(cell)
    b = 0.0
    if t["spell"]:
        val = KN.spell_value(tr, p, cid, y, x, spell_lead(cid))[0]   # v2: mit Vorhalt (LEAD=0 -> wie vorher)
        b += 1.2 * (val - cost)                        # Zauber nur fuer Wert
        return b
    if thr:
        near = [q for q in thr if math.hypot((q[1] - y) * KN.ARENA_L, (q[2] - x) * KN.ARENA_W) <= 8.0] or thr[:1]
        big = max(near, key=lambda q: q[3])
        cs = KN.counter_score(cid, big[0].card)
        b += 2.0 * cs
        # Platzierung: nah an der Bedrohung, gleiche Spur (sonst laeuft sie vorbei)
        dist = math.hypot((big[1] - y) * KN.ARENA_L, (big[2] - x) * KN.ARENA_W)
        b -= P["dist_pen"] * min(10.0, max(0.0, dist - 3.0))
        if (big[2] < 0.5) != (x < 0.5) and abs(big[2] - 0.5) > 0.1 and not t["building"]:
            b -= 1.0
        # positiver Tausch: nicht teurer verteidigen als noetig
        b -= 0.35 * max(0.0, cost - max(1.0, big[3]))
        if t["bldg"]:
            b -= 1.5                                   # Gebaeude-Jaeger verteidigen nicht
    else:
        if t["building"] and role == "building":
            b -= 1.0                                   # Abwehrgebaeude ohne Bedrohung = Verschwendung
        if role in ("wincon", "tank") or t["bldg"]:
            b -= 1.2 * KN.opp_counter_prob(tr, p, cid)  # Gegner hat den Konter gerade auf der Hand
            if tr.elx_known(1 - p) and e_opp <= PUNISH_OPP_MAX and elixir >= PUNISH_OWN_MIN \
                    and src in ("bruecke", "tasche", "belagerung"):
                b += P["punish_bonus"]                 # bestrafen
            if elixir >= 9 and src == "hinten":
                b += 0.8                               # nicht lecken, Push hinten aufbauen
        if tr.mult() >= 2 and src in ("bruecke", "dahinter", "tasche", "belagerung"):
            b += 0.3                                   # doppeltes Elixier: Druck machen
    return b


def decide(tr, p, pol, x, hand, legal, ps, z, h2, v, p_tick, rng, greedy, explore):
    """-> (want, choice) ; choice = dict(k, cell, src, score, q, reason) oder None"""
    elixir = tr.elx(p)
    e_opp = tr.elx(1 - p)
    thr = KN.threats(tr, p)
    meta = pol.meta
    n_own = meta.get("n_own_matches", 0)
    w_rule = max(0.0, 1.0 - n_own / 500.0) * P["rule_scale"]   # nach ~500 eigenen Matches: nur noch Netz
    w_prior = 0.25 + 0.5 * min(1.0, n_own / 300.0)     # Netz-Vorschlag zaehlt mehr, je mehr er selbst gespielt hat
    q_r = meta.get("q_adv_r", 0.0) if meta.get("n_q", 0) >= 50 else 0.0
    w_q = max(0.0, min(1.0, 2.0 * q_r))
    q_sd = meta.get("q_adv_sd", 3.0)

    leak = elixir >= 9.6
    close = [q for q in thr if q[1] < P['def_y']]
    # --- Zauber mit Wert? ---
    spell_hit = None
    for k in range(4):
        if not legal[k] or hand[k] is None or not KN.T(hand[k])["spell"]:
            continue
        c, val, kills = spell_best(tr, p, hand[k])
        if LEAD > 0:                                    # v2: mit Vorhalt besser? dann den nehmen
            m2 = placement_mask(tr, p, hand[k])
            c2, val2, _ = KN.best_spell_cell(tr, p, hand[k], m2, cell_center, N_CELLS, spell_lead(hand[k]))
            if c2 is not None and val2 > val:
                c, val = c2, val2
        cost = card_cost(hand[k]) or 4
        if c is not None and val >= cost + P['spell_margin'] and (spell_hit is None or val - cost > spell_hit[2]):
            spell_hit = (k, c, val - cost)
    # --- Profi-Regeln als WEICHE Schubser auf die Spiel-Wahrscheinlichkeit (keine Sperren mehr) ---
    # Staerke w_rule sinkt mit eigener Erfahrung bis auf 0 -> am Ende entscheidet das Netz allein.
    lg = math.log(max(1e-6, p_tick)) - math.log(max(1e-6, 1 - p_tick))
    nudges = []
    if spell_hit:
        nudges.append((6.0, f"zauber +{spell_hit[2]:.1f}"))
    if close and max([KN.counter_vs_threats(hand[k], close)[1] for k in range(4) if legal[k]] or [-1]) >= 0.2:
        nudges.append((6.0, "abwehr"))
    if leak:
        nudges.append((6.0, "volles elixier"))
    if not thr and tr.elx_known(1 - p) and e_opp <= PUNISH_OPP_MAX and elixir >= PUNISH_OWN_MIN \
            and any(legal[k] and card_role(hand[k]) in ("wincon", "tank") for k in range(4)):
        nudges.append((4.0, "bestrafen"))
    if not thr and tr.elx_known(1 - p) and e_opp - elixir >= P['hold_diff'] and elixir < 9:
        nudges.append((-3.0, None))                     # zurueckhalten
    if not thr and not leak and elixir < (P["save_elx"] if tr.mult() < 2 else P["save_elx"] - 2):
        nudges.append((-3.0, None))                     # Elixier sparen
    lg += w_rule * sum(v for v, _ in nudges)
    p_play = 1 / (1 + math.exp(-max(-30.0, min(30.0, lg))))
    want = (p_play >= 0.5) if greedy else (rng.random() < p_play)
    if leak and legal.any():
        want = True                                     # harte Regel: bei vollem Elixier immer spielen (nicht lecken)
    pos = [r for v, r in nudges if v > 0 and r]
    reason = (pos[0] if pos else "netz") if want else None
    if not want or not legal.any():
        return False, None

    # --- Kandidaten + Suche ---
    cands = []                                          # (k, cell, src, prior)
    for k in range(4):
        if not legal[k]:
            continue
        cid = hand[k]
        mask = placement_mask(tr, p, cid)
        pc = pol.place(h2, z[k], mask)
        for c, src in candidates(tr, p, cid, pc, mask, thr).items():
            # Netz-Vorschlag, begrenzt: ein unsicheres Netz soll Profi-Wissen nicht erschlagen
            prior = max(-4.0, math.log(ps[k] + 1e-6)) + max(-4.0, math.log(pc[c] + 1e-6))
            cands.append((k, c, src, prior))
    if not cands:
        return False, None
    AF = np.stack([action_feats(tr, p, hand[k], c, thr) for k, c, _, _ in cands])
    q = pol.q(x, AF) if w_q > 0 else np.full(len(cands), v, np.float32)
    scores = []
    for (k, c, src, prior), qv in zip(cands, q):
        s = w_prior * prior + w_q * (float(qv) - v) / q_sd \
            + w_rule * pro_bonus(tr, p, hand[k], c, thr, elixir, e_opp, src)
        if spell_hit and k == spell_hit[0] and c == spell_hit[1]:
            s += 6.0 * w_rule                           # Wert-Zauber: starker, aber weicher Schubser
        scores.append(s)
        if DEBUG:
            print(f"   {hand[k]} c={c} {src:8s} prior={w_prior*prior:+.2f} q={w_q * (float(qv) - v) / q_sd:+.2f} "
                  f"regel={w_rule * pro_bonus(tr, p, hand[k], c, thr, elixir, e_opp, src):+.2f}")
    scores = np.asarray(scores)
    # --- Simulator: die besten Kandidaten ein paar Sekunden vorausrechnen ---
    sim_r = meta.get("sim_r", 0.0) if meta.get("n_sim", 0) >= 30 else 0.0
    w_sim = max(0.0, min(1.0, 2.0 * sim_r)) * P["sim_scale"]
    sim_adv = [None] * len(cands)
    if w_sim > 0 and KW is not None:
        top = list(np.argsort(-scores)[:SIM_TOP])
        res, cov = SIM.evaluate(tr, KW, p, [(hand[cands[j][0]], cell_center(cands[j][1])) for j in top])
        if res is not None:
            sd = meta.get("sim_sd", 3.0)
            for j, r in zip(top, res):
                if r is not None:
                    sim_adv[j] = r
                    scores[j] += w_sim * r / sd
            # nicht simulierte Kandidaten duerfen nicht allein dadurch gewinnen
            for j in range(len(cands)):
                if j not in top:
                    scores[j] -= 1.0
    if greedy:
        i = int(np.argmax(scores))
    else:
        pr = np.exp(scores - scores.max()); pr /= pr.sum()
        i = int(rng.choice(len(pr), p=pr))
    k, c, src, prior = cands[i]
    if not greedy and explore > 0 and rng.random() < explore and not KN.T(hand[k])["spell"]:
        mask = placement_mask(tr, p, hand[k])
        c, src = int(rng.choice(np.where(mask)[0])), "erkunden"
    return True, {"k": k, "cell": int(c), "src": src, "score": float(scores[i]), "q": float(q[i]),
                  "reason": reason, "n_cands": len(cands), "sim": sim_adv[i]}