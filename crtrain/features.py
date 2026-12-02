# features.py (v4) -- Merkmale fuer Training UND Live, gebaut aus dem GameTracker.
# v4: Profi-Wissen (knowledge.py) als Merkmale: Konter je Handkarte gegen die aktuellen
#     Bedrohungen, Zauber-Wert, Luft/Schwarm/Gebaeude-Jaeger auf unserer Haelfte,
#     Bestrafungs-Fenster, Konter des Gegners im Zyklus; dazu Zug-Merkmale fuer den Zugbewerter.
# Perspektive immer eines Spielers p: y 0 = eigene Grundlinie, 1 = gegnerische,
# x 0 = links, 1 = rechts (aus Sicht von p).
# v4.1 (2026-12-02): Gegner-Tuerme NICHT mehr links/rechts vertauscht. Seit tracker v4h wird x nicht
#     gespiegelt -> Turm "L" ist fuer BEIDE Spieler die Bildschirm-linke Seite. Betrifft: Turm-Merkmale,
#     Gegner-Turm in den Zug-Merkmalen und die erlaubte "Tasche" nach zerstoertem Prinzessinnenturm
#     (vorher auf der falschen Seite erlaubt -> Tipp wurde vom Spiel abgelehnt).
import math
import numpy as np

from cards import CARDS, ROLES
from tracker import (GameTracker, unit_coords, persp, player_hand, pos_key, ANYWHERE,  # noqa: F401
                     card_cost, card_role)
import knowledge as KN

FEATURE_VERSION = 4
K_UNITS = 10                              # Einheiten je Seite im Zustand
ROLE_IDX = {r: i for i, r in enumerate(ROLES)}
NR = len(ROLES)
U_FEAT = 8 + NR                           # y, x, hp, groesse, kosten, wert, alter, da + rolle
SLOT_FEAT = 3 + NR + 7                    # kosten, bezahlbar, bekannt + rolle + Profi-Wissen
X_BINS, Y_BINS = 9, 16                    # Platzierungs-Raster ueber das ganze Feld
N_CELLS = X_BINS * Y_BINS
TROOP_MAX_YB = 6                          # Truppen: Reihen 0..6 (mit Abstand zum Fluss)
N_PRO = 8                                 # globale Profi-Merkmale
FEAT_DIM = 6 + 10 + 2 * K_UNITS * U_FEAT + 6 + 4 * SLOT_FEAT + SLOT_FEAT + (NR + 2) + (5 + NR) + N_PRO


def role_vec(cid):
    v = [0.0] * NR
    r = card_role(cid) if cid is not None else None
    if r in ROLE_IDX:
        v[ROLE_IDX[r]] = 1.0
    return v


def slot_vec(cid, elixir, tr=None, p=None, thr=None):
    """Merkmale einer Karte auf der Hand (fuer die Slot-Wahl)"""
    if cid is None:
        return [0.0] * SLOT_FEAT
    c = card_cost(cid)
    known = c is not None
    c = c if known else 4
    base = [c / 10.0, 1.0 if c <= elixir + 1e-6 else 0.0, 1.0 if known else 0.0] + role_vec(cid)
    t = KN.T(cid)
    ca, cb = KN.counter_vs_threats(cid, thr) if thr else (0.0, 0.0)
    sv = 0.0
    if tr is not None and t["spell"] and thr is not None:
        sv = min(3.0, spell_best(tr, p, cid)[1] / max(1.0, c))
    oc = KN.opp_counter_prob(tr, p, cid) if (tr is not None and not t["spell"]) else 0.5
    return base + [ca, cb, float(t["hits_air"]), float(t["splash"]), float(t["bldg"]), sv / 3.0, oc]


def spell_best(tr, p, cid):
    """beste Zauber-Zelle (pro Tick im Tracker zwischengespeichert)"""
    cache = tr.__dict__.setdefault("_spell_cache", {})
    key = (tr.n, tr.t, p, cid)
    r = cache.get(key)
    if r is None:
        if len(cache) > 32:
            cache.clear()
        m = placement_mask(tr, p, cid)
        r = KN.best_spell_cell(tr, p, cid, m, cell_center, N_CELLS)
        cache[key] = r
    return r


def slot_info(tr, p):
    """-> (Hand-IDs[4] oder None, Slot-Merkmale 4xSLOT_FEAT, bezahlbar[4])"""
    hand = tr.hand[p] if tr.hand[p] else None
    e = tr.elx(p)
    thr = KN.threats(tr, p)
    feats, legal = [], []
    for k in range(4):
        cid = hand[k] if hand and k < len(hand) else None
        sv = slot_vec(cid, e, tr, p, thr)
        feats.append(sv)
        legal.append(cid is not None and sv[1] > 0.5)
    return hand, np.asarray(feats, np.float32), np.asarray(legal, bool)


def featurize(tr, p):
    o = 1 - p
    t = tr.rel_t()
    m = tr.mult()
    f = [tr.elx(p) / 10.0, tr.elx(o) / 10.0, 0.0 if tr.readable[o] else 1.0,
         m / 3.0, min(t, 300.0) / 300.0, 1.0 if t > 180 else 0.0]
    # Tuerme: eigene L/R/K, gegnerische L/R/K (links/rechts aus Sicht von p)
    for s in (p, o):
        tw = tr.towers_of(s)
        keys = ("L", "R")                       # v4.1: L/R = Bildschirm-Seite fuer beide Spieler
        f += [tr.tower_frac(tw.get(keys[0])), tr.tower_frac(tw.get(keys[1])), tr.tower_frac(tw.get("K")),
              1.0 if tr.king_active(s) else 0.0, tr.crowns(s) / 3.0]
    # Einheiten
    own, enemy = [], []
    lane_own, lane_enemy_half = [0.0, 0.0], [0.0, 0.0]
    tot = [0.0, 0.0]
    for u in tr.units.values():
        if u.owner is None or u.yx is None or p not in tr.dirs:
            continue
        y, x = persp(u.yx, tr.dirs[p])
        hp = max(0.0, u.hp / u.mh) if u.mh else 0.0
        cost = card_cost(u.card) if u.card is not None else None
        cost = cost if cost is not None else u.value
        age = min(10.0, (tr.t - u.born) / 1000.0) / 10.0
        row = [y, x, hp, math.log(max(u.mh, 1)) / 10.0, cost / 10.0, u.value / 5.0, age, 1.0] + role_vec(u.card)
        if u.owner == p:
            own.append(row)
            lane_own[0 if x < 0.5 else 1] += u.value * hp
            tot[0] += u.value * hp
        else:
            enemy.append(row)
            tot[1] += u.value * hp
            if y < 0.5:
                lane_enemy_half[0 if x < 0.5 else 1] += u.value * hp
    own.sort(key=lambda r: -r[0])          # am weitesten vorne zuerst
    enemy.sort(key=lambda r: r[0])         # naechste Bedrohung zuerst
    for lst in (own, enemy):
        for i in range(K_UNITS):
            f += lst[i] if i < len(lst) else [0.0] * U_FEAT
    f += [lane_own[0] / 10, lane_own[1] / 10, lane_enemy_half[0] / 10, lane_enemy_half[1] / 10,
          tot[0] / 10, tot[1] / 10]
    # eigene Hand + naechste Karte
    _, sf, _ = slot_info(tr, p)
    f += sf.reshape(-1).tolist()
    f += slot_vec(tr.next_card(p), tr.elx(p), tr, p, KN.threats(tr, p))
    # wahrscheinliche Gegner-Hand (aus seinem Kartenzyklus)
    cards, unknown = tr.likely_hand(o)
    rc = [0.0] * NR
    for c in cards:
        r = card_role(c)
        if r in ROLE_IDX:
            rc[ROLE_IDX[r]] += 0.25
    f += rc + [unknown / 4.0, 1.0 if any(card_role(c) == "spell" for c in cards) else 0.0]
    # letzter Gegner-Zug
    pl = tr.last_opp_play[o]
    if pl is not None and p in tr.dirs:
        age = min(10.0, (tr.t - pl["t"]) / 1000.0) / 10.0
        yx = persp(pl["first_yx"], tr.dirs[p]) if pl["first_yx"] is not None else (0.5, 0.5)
        c = card_cost(pl["card"]) if pl["card"] is not None else pl["cost"]
        f += [1.0, age, yx[0], yx[1], (c or 0) / 10.0] + role_vec(pl["card"])
    else:
        f += [0.0] * (5 + NR)
    f += pro_feats(tr, p)
    v = np.asarray(f, dtype=np.float32)
    assert v.shape[0] == FEAT_DIM, (v.shape, FEAT_DIM)
    return v


def pro_feats(tr, p):
    """globale Profi-Merkmale: was steht auf unserer Haelfte, Bestrafungs-Fenster, Konter"""
    o = 1 - p
    thr = KN.threats(tr, p)
    air = sum(t[3] for t in thr if t[0].card is not None and KN.T(t[0].card)["air"])
    swarm = sum(1 for t in thr if t[0].card is not None and KN.T(t[0].card)["count"] >= 3)
    bldg = sum(t[3] for t in thr if t[0].card is not None and KN.T(t[0].card)["bldg"])
    e_p, e_o = tr.elx(p), tr.elx(o)
    punish = 1.0 if (e_o <= 3.0 and e_p >= 6.0 and not thr) else 0.0
    hand = tr.hand[p] or []
    best = max([KN.counter_vs_threats(c, thr)[1] for c in hand
                if card_cost(c) is not None and card_cost(c) <= e_p + 1e-6] or [0.0]) if thr else 0.0
    win = [c for c in hand if card_role(c) in ("wincon", "tank")]
    oc = min([KN.opp_counter_prob(tr, p, c) for c in win] or [0.5])
    return [air / 10.0, swarm / 10.0, bldg / 10.0, (e_p - e_o) / 10.0, punish, best,
            1.0 if e_p >= 9 else 0.0, oc]


# ---- Zug-Merkmale (fuer den Zugbewerter) --------------------------------------------
AF_DIM = 5 + 1 + NR + 6 + 6 + 1 + 1 + 3 + 1


def action_feats(tr, p, cid, cell, thr=None):
    """Merkmale eines moeglichen Zugs (Karte cid auf Zelle cell) aus Sicht von p"""
    if thr is None:
        thr = KN.threats(tr, p)
    y, x = cell_center(cell)
    t = KN.T(cid) or KN.traits(cid)
    c = card_cost(cid)
    c = c if c is not None else 4
    f = [y, x, abs(x - 0.5), 1.0 if x < 0.5 else 0.0, 1.0 if y < 0.1 else 0.0, c / 10.0] + role_vec(cid)
    f += [float(t["air"]), float(t["hits_air"]), float(t["bldg"]), float(t["splash"]),
          float(t["antitank"]), min(15, t["count"]) / 15.0]
    if thr:
        near = min(thr, key=lambda q: (q[1] - y) ** 2 * 3.2 + (q[2] - x) ** 2)
        dy, dx = (near[1] - y) * KN.ARENA_L, (near[2] - x) * KN.ARENA_W
        f += [1.0, math.hypot(dx, dy) / 20.0, dy / 16.0, dx / 9.0, near[3] / 5.0,
              KN.counter_score(cid, near[0].card)]
        loc = [q for q in thr if math.hypot((q[1] - y) * KN.ARENA_L, (q[2] - x) * KN.ARENA_W) <= 6.0]
        f += [KN.counter_vs_threats(cid, loc)[0] if loc else 0.0]
    else:
        f += [0.0] * 6 + [0.0]
    sv = KN.spell_value(tr, p, cid, y, x)[0] / max(1.0, c) if t["spell"] else 0.0
    f += [min(3.0, sv) / 3.0]
    lane_e = sum(q[3] for q in thr if (q[2] < 0.5) == (x < 0.5))
    lane_o = 0.0
    if p in tr.dirs:
        for u in tr.units.values():
            if u.owner == p:
                yx = tr.yx_of(u, p)
                if yx and (yx[1] < 0.5) == (x < 0.5):
                    lane_o += u.value
    tw = tr.towers_of(1 - p)
    opp_tower = tr.tower_frac(tw.get("L" if x < 0.5 else "R"))      # v4.1: gleiche Bildschirm-Seite
    f += [lane_e / 10.0, lane_o / 10.0, opp_tower]
    f += [y - 0.5]
    assert len(f) == AF_DIM, (len(f), AF_DIM)
    return np.asarray(f, np.float32)


# ---- Platzierung --------------------------------------------------------------------
def cell_of(y, x):
    yb = min(Y_BINS - 1, max(0, int(y * Y_BINS)))
    xb = min(X_BINS - 1, max(0, int(x * X_BINS)))
    return yb * X_BINS + xb


def cell_center(c):
    yb, xb = divmod(int(c), X_BINS)
    return (yb + 0.5) / Y_BINS, (xb + 0.5) / X_BINS


def placement_mask(tr, p, cid):
    """erlaubte Zellen fuer Karte cid: Zauber + Miner/Bohrer ueberall, Truppen/Gebaeude
    auf die eigene Haelfte, plus 'Tasche' auf der Spur mit zerstoertem Prinzessinnenturm"""
    m = np.zeros((Y_BINS, X_BINS), bool)
    if cid is not None and (card_role(cid) == "spell" or cid in ANYWHERE):
        m[:, :] = True
        return m.reshape(-1)
    m[:TROOP_MAX_YB + 1, :] = True
    tw = tr.towers_of(1 - p)
    # v4.1: gegnerischer Turm "L" steht auf der Bildschirm-linken Seite (x nicht gespiegelt)
    if tw.get("L") and tr.tower_frac(tw["L"]) <= 0:
        m[TROOP_MAX_YB + 2:TROOP_MAX_YB + 5, :4] = True
    if tw.get("R") and tr.tower_frac(tw["R"]) <= 0:
        m[TROOP_MAX_YB + 2:TROOP_MAX_YB + 5, 5:] = True
    return m.reshape(-1)
