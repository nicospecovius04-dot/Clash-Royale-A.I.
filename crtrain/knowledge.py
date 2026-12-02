# knowledge.py -- Profi-Wissen ueber Karten, das der Bot NICHT erst muehsam erlernen soll.
#
# Quelle: allgemeines Clash-Royale-Spielwissen (Zielwahl, Flug, Flaechenschaden, Zauber-
# Radien in Feldern). NICHT aus deinem Build gemessen. Die Werte sind bewusst grob
# (Stufen statt Schadenszahlen): sie dienen als Startwissen und als Merkmale,
# das Netz und der Zugbewerter lernen die echten Auswirkungen aus den Matches dazu.
# Alles Anpassbare steht in diesem einen File.
#
# v2 (2026-12-02): Gegner-Tuerme im Zauber-Wert auf die v4h-Perspektive umgestellt (x wird NICHT
#     gespiegelt: Gegner-"L" = Bildschirm links = x ~0.19, vorher faelschlich 0.81). Zauber-Wert
#     kann Einheiten um `lead` Sekunden vorausrechnen (gemessene Laufgeschwindigkeit aus tp).
import math
import numpy as np

from cards import CARDS

ARENA_W, ARENA_L = 18.0, 32.0          # Feld in Kacheln (Breite x Laenge), fuer Zauber-Radien

# ---- Einheiten-Eigenschaften (per Name) --------------------------------------------
FLYING = {"Minions", "Balloon", "Minion Horde", "Baby Dragon", "Lava Hound", "Mega Minion",
          "Inferno Dragon", "Bats", "Flying Machine", "Electro Dragon", "Skeleton Dragons", "Phoenix",
          "Super Lava Hound", "Skeleton Barrel"}
HITS_AIR = {"Archers", "Minions", "Musketeer", "Baby Dragon", "Witch", "Wizard", "Spear Goblins",
            "Minion Horde", "Ice Wizard", "Princess", "Three Musketeers", "Fire Spirit", "Ice Spirit",
            "Electro Spirit", "Heal Spirit", "Mega Minion", "Dart Goblin", "Electro Wizard", "Hunter",
            "Executioner", "Night Witch", "Bats", "Zappies", "Flying Machine", "Magic Archer",
            "Electro Dragon", "Firecracker", "Inferno Dragon", "Archer Queen", "Skeleton Dragons",
            "Phoenix", "Mother Witch", "Super Witch", "Super Archers", "Super Magic Archer", "Rascals",
            "Goblin Gang", "Tesla", "Inferno Tower", "Goblin Hut", "Furnace", "Lava Hound",
            "Super Lava Hound"}
BLDG_ONLY = {"Giant", "Golem", "Balloon", "Hog Rider", "Royal Giant", "Lava Hound", "Battle Ram",
             "Ram Rider", "Wall Breakers", "Royal Hogs", "Goblin Giant", "Elixir Golem", "Electro Giant",
             "Skeleton Barrel", "Super Lava Hound", "Santa Hog Rider"}
SPLASH = {"Valkyrie", "Wizard", "Baby Dragon", "Bomber", "Witch", "Executioner", "Bowler", "Princess",
          "Dark Prince", "Mega Knight", "Firecracker", "Electro Wizard", "Ice Wizard", "Magic Archer",
          "Sparky", "Bomb Tower", "Electro Dragon", "Hunter", "Royal Ghost", "Skeleton Dragons",
          "Fire Spirit", "Ice Spirit", "Electro Spirit", "Giant Skeleton", "Golden Knight",
          "Skeleton King", "Monk", "Electro Giant", "Phoenix", "Super Witch", "Mortar",
          "Super Magic Archer"}
ANTITANK = {"P.E.K.K.A", "Mini P.E.K.K.A", "Prince", "Inferno Tower", "Inferno Dragon", "Hunter",
            "Elite Barbarians", "Barbarians", "Lumberjack", "Mighty Miner", "Skeleton Army",
            "Goblin Gang", "Minion Horde", "Mega Minion", "Bandit", "Guards", "Goblins", "Knight",
            "Night Witch", "Super Mini P.E.K.K.A", "Cannon", "Tesla", "Rascals", "Fisherman"}
STUN = {"Electro Wizard", "Electro Spirit", "Zappies", "Electro Dragon", "Electro Giant", "Ice Wizard",
        "Ice Spirit"}
COUNT = {"Skeleton Army": 15, "Minion Horde": 6, "Goblin Gang": 6, "Bats": 5, "Barbarians": 5,
         "Royal Recruits": 6, "Royal Hogs": 4, "Goblins": 4, "Skeletons": 3, "Spear Goblins": 3,
         "Minions": 3, "Guards": 3, "Three Musketeers": 3, "Rascals": 3, "Zappies": 3,
         "Elite Barbarians": 2, "Skeleton Dragons": 2, "Wall Breakers": 2, "Archers": 2,
         "Super Archers": 2}

# ---- Zauber: (Radius in Kacheln, Stufe, trifft Luft, Form) -------------------------
# Stufe: 0 = kein Schaden (Rage/Freeze/Clone/Mirror), 1 = leicht (Schwaerme),
#        2 = mittel (+ Unterstuetzer), 3 = schwer (+ die meisten Mittel-Einheiten)
# Form 'roll' = rollt von der Zielzelle Richtung Gegner (Log, Barbarian Barrel)
SPELLS = {"Zap": (2.5, 1, True, "circle"), "Arrows": (4.0, 1, True, "circle"),
          "The Log": (1.95, 1, False, "roll", 10.1), "Barbarian Barrel": (1.3, 1, False, "roll", 4.5),
          "Giant Snowball": (2.5, 1, True, "circle"), "Fireball": (2.5, 2, True, "circle"),
          "Poison": (3.5, 2, True, "circle"), "Earthquake": (3.5, 1, False, "circle"),
          "Royal Delivery": (3.0, 2, True, "circle"), "Tornado": (5.5, 1, True, "circle"),
          "Rocket": (2.0, 3, True, "circle"), "Lightning": (3.5, 3, True, "circle"),
          "Party Rocket": (2.5, 2, True, "circle"), "Freeze": (3.0, 0, True, "circle"),
          "Rage": (5.0, 0, True, "circle"), "Clone": (3.0, 0, True, "circle"),
          "Mirror": (0.0, 0, True, "circle")}
KILLS_BY_TIER = {1: {"swarm"}, 2: {"swarm", "ranged"}, 3: {"swarm", "ranged", "dps"}}
TOWER_HIT = {1: 0.4, 2: 1.2, 3: 2.5}     # Elixier-Wert eines Turmtreffers je Stufe (grob)


def name_of(cid):
    return CARDS[cid][0] if cid in CARDS else None


def role_of(cid):
    return CARDS[cid][2] if cid in CARDS else None


def traits(cid):
    """-> dict: air, hits_air, bldg, splash, antitank, stun, count, spell"""
    n = name_of(cid)
    r = role_of(cid)
    sp = n in SPELLS
    return {"air": n in FLYING, "hits_air": (n in HITS_AIR) or (sp and SPELLS[n][2]),
            "bldg": n in BLDG_ONLY, "splash": n in SPLASH or (sp and SPELLS[n][1] > 0),
            "antitank": n in ANTITANK, "stun": n in STUN or n == "Zap",
            "count": COUNT.get(n, 1), "spell": sp or r == "spell", "building": r == "building"}


_TCACHE = {}


def T(cid):
    t = _TCACHE.get(cid)
    if t is None:
        t = traits(cid) if cid is not None else None
        _TCACHE[cid] = t
    return t


def counter_score(ours, theirs):
    """Wie gut kontert unsere Karte `ours` die gegnerische Einheit `theirs`? -1 .. +1
    (Regelwissen; der gelernte Teil kommt aus den Matches dazu)"""
    if ours is None:
        return 0.0
    if theirs is None:                                # gegnerische Karte unbekannt: grobe Einschaetzung
        a = T(ours)
        if a is None:
            return 0.0
        if a["bldg"]:
            return -0.8
        if a["spell"]:
            return 0.1
        return 0.4 if (a["building"] or a["antitank"] or a["splash"]) else 0.3
    a, b = T(ours), T(theirs)
    ra, rb = role_of(ours), role_of(theirs)
    if a is None or b is None:
        return 0.0
    if a["spell"]:
        n = name_of(ours)
        r, tier, air = SPELLS.get(n, (0, 0, True, "circle"))[:3]
        if b["air"] and not air:
            return -1.0
        if tier == 0:
            return 0.0
        return 0.8 if rb in KILLS_BY_TIER[tier] else (-0.2 if rb == "tank" else 0.1)
    s = 0.0
    if b["air"] and not a["hits_air"]:
        return -1.0                                   # trifft gar nicht
    if a["bldg"]:
        return -0.8                                   # Gebaeude-Jaeger verteidigen nicht
    s += 0.2                                          # kann ihn ueberhaupt angreifen
    if b["air"]:
        s += 0.3                                      # gegen Luft zaehlt jeder, der hochschiessen kann
    if b["bldg"]:
        s += 0.2                                      # Gebaeude-Jaeger wehrt sich nicht
    if b["count"] >= 3:
        s += 0.8 if a["splash"] else -0.3 * (1 if a["count"] == 1 else 0)
    if rb == "tank" or b["bldg"]:
        if a["antitank"]:
            s += 0.8
        if a["count"] >= 3 and not b["splash"] and not b["air"]:
            s += 0.3
        if a["building"] and b["bldg"]:
            s += 0.6                                  # Gebaeude zieht den Gebaeude-Jaeger weg
        if a["count"] >= 3 and b["splash"]:
            s -= 0.6
    if rb in ("ranged", "dps") and not b["air"]:
        if a["count"] >= 2 or ra == "dps":
            s += 0.3
    if b["splash"] and a["count"] >= 3:
        s -= 0.5
    if a["stun"] and name_of(theirs) in ("Inferno Tower", "Inferno Dragon", "Sparky"):
        s += 0.6
    return max(-1.0, min(1.0, s))


# ---- Zauber-Ziel nach Wert ---------------------------------------------------------
def spell_area(cid):
    n = name_of(cid)
    if n not in SPELLS:
        return None
    return SPELLS[n]


def _in_area(area, cy, cx, y, x):
    """liegt (y, x) im Zauber an Zelle (cy, cx)? Koordinaten normiert aus Sicht des Werfers"""
    r = area[0]
    if area[3] == "roll":
        ln = area[4]
        return abs(x - cx) * ARENA_W <= r and 0 <= (y - cy) * ARENA_L <= ln
    dx, dy = (x - cx) * ARENA_W, (y - cy) * ARENA_L
    return dx * dx + dy * dy <= r * r


def spell_value(tr, p, cid, cy, cx, lead=0.0):
    """Elixier-Wert eines Zaubers an (cy, cx) aus Sicht von p: getroffener gegnerischer Wert
    (sicher getoetet = voll, sonst Anteil) + Turmtreffer - eigene Einheiten im Bereich (Freundbeschuss
    gibt es nicht, aber verschwendet). -> (wert, getoetet_n)"""
    area = spell_area(cid)
    if area is None or area[1] == 0 or p not in tr.dirs:
        return 0.0, 0
    tier = area[1]
    kill_roles = KILLS_BY_TIER[tier]
    val, kills = 0.0, 0
    for u in tr.units.values():
        if u.owner != 1 - p:
            continue
        yx = tr.yx_ahead(u, p, lead) if lead > 0 else tr.yx_of(u, p)
        if yx is None or not _in_area(area, cy, cx, yx[0], yx[1]):
            continue
        t = T(u.card) if u.card is not None else None
        if t is not None and t["air"] and not area[2]:
            continue
        hpf = max(0.0, u.hp / u.mh) if u.mh else 1.0
        role = role_of(u.card) if u.card is not None else None
        killable = role in kill_roles if role is not None else (u.value <= 1.0 and tier >= 1)
        if killable:
            val += u.value * hpf
            kills += 1
        else:
            val += u.value * hpf * 0.12 * tier
    # Turmtreffer: gegnerische Tuerme aus Sicht von p (Lage grob aus dem Feld-Raster)
    if True:
        tw = tr.towers_of(1 - p)
        for key, (ty, tx) in (("L", (0.81, 0.19)), ("R", (0.81, 0.81)), ("K", (0.92, 0.5))):
            # v2: L/R = Bildschirm-Seite, fuer beide Spieler gleich (tracker v4h: x nicht gespiegelt)
            b = tw.get(key)
            if b is None or tr.tower_frac(b) <= 0:
                continue
            if _in_area(area, cy, cx, ty, tx) or (area[0] >= 2.0 and abs(ty - cy) * ARENA_L <= area[0] + 1.5
                                                   and abs(tx - cx) * ARENA_W <= area[0] + 1.5):
                v = TOWER_HIT[tier]
                if tr.tower_frac(b) < 0.12 * tier:
                    v += 10.0 if key != "K" else 20.0      # Turm faellt wahrscheinlich
                val += v
    return val, kills


def best_spell_cell(tr, p, cid, mask, cell_center, n_cells, lead=0.0):
    """beste Zelle fuer Zauber cid -> (zelle, wert, getoetet) oder (None, 0, 0).
    lead > 0: Einheiten an der Stelle, an der sie in `lead` Sekunden stehen (nur live, nicht im Training)"""
    best = (None, 0.0, 0)
    for c in range(n_cells):
        if not mask[c]:
            continue
        cy, cx = cell_center(c)
        v, k = spell_value(tr, p, cid, cy, cx, lead)
        if v > best[1]:
            best = (c, v, k)
    return best


# ---- Bedrohungen und Konter --------------------------------------------------------
def threats(tr, p, ymax=0.5):
    """gegnerische Einheiten auf p's Haelfte -> Liste (unit, y, x, wert)"""
    out = []
    if p not in tr.dirs:
        return out
    for u in tr.units.values():
        if u.owner != 1 - p:
            continue
        yx = tr.yx_of(u, p)
        if yx is None or yx[0] > ymax:
            continue
        hpf = max(0.0, u.hp / u.mh) if u.mh else 1.0
        out.append((u, yx[0], yx[1], u.value * hpf))
    out.sort(key=lambda t: (t[1], -t[3]))
    return out


def counter_vs_threats(cid, thr):
    """wertgewichteter Konter-Score einer Karte gegen alle Bedrohungen, und gegen die groesste"""
    if not thr or cid is None:
        return 0.0, 0.0
    tot = sum(t[3] for t in thr) or 1.0
    avg = sum(counter_score(cid, t[0].card) * t[3] for t in thr) / tot
    big = max(thr, key=lambda t: t[3])
    return avg, counter_score(cid, big[0].card)


def opp_counter_prob(tr, p, cid):
    """Wahrscheinlichkeit, dass der Gegner gerade einen guten Konter gegen cid auf der Hand hat
    (aus seinem Kartenzyklus); 0.5 wenn unbekannt"""
    o = 1 - p
    cards, unknown = tr.likely_hand(o)
    deck = tr.deck[o]
    if not deck:
        return 0.5
    has = any(counter_score(c, cid) >= 0.5 for c in cards)
    if has:
        return 1.0
    if unknown <= 0:
        return 0.0
    rest = [c for c in deck if c not in cards]
    if not rest:
        return 0.3 * unknown / 4.0
    frac = sum(1 for c in rest if counter_score(c, cid) >= 0.5) / len(rest)
    return min(1.0, frac * unknown / 2.0)
