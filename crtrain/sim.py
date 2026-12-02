# sim.py -- vereinfachter Kampfsimulator: rechnet ab dem aktuellen Spielzustand ein paar
# Sekunden voraus (Laufen, Zielwahl, Schaden, Tuerme) -- mit und ohne einen Kandidaten-Zug.
#
# Er rechnet NUR mit gemessenen Werten aus kartenwerte.json. Einheiten ohne Messung laufen
# als "unbekannt" mit (stehen da, ziehen Feuer, machen keinen Schaden) und senken die
# Abdeckung; bei zu wenig Abdeckung oder ungemessenem Kandidaten liefert er None
# (= Simulator schweigt). Wie stark er zaehlt, entscheidet seine Selbstpruefung im Training
# (sim_r: passt seine Vorhersage zu dem, was in den Matches wirklich passiert ist?).
#
# Vereinfachungen (bewusst): kein Fluss/Bruecken-Weg, keine Flaechenschaden-Verteilung,
# kein Rueckstoss/Betaeubung, Zauber nicht simuliert (das macht knowledge.spell_value).
import math

import knowledge as KN
from tracker import card_cost, W_PRINCESS, W_KING

L, W = KN.ARENA_L, KN.ARENA_W
SIGHT = 5.5
DEPLOY_S = 1.0
TOWER_POS = {"K": (0.08, 0.5), "L": (0.19, 0.19), "R": (0.19, 0.81)}   # aus Sicht des Besitzers


class SU:
    __slots__ = ("owner", "Y", "X", "hp", "mh", "speed", "rng", "dps", "air", "hits_air", "bldg",
                 "value", "tower", "wait", "known", "kind")

    def __init__(self, **k):
        self.wait = 0.0
        self.known = True
        self.tower = False
        self.kind = None
        for a, v in k.items():
            setattr(self, a, v)


def _vals(kw, cid):
    e = (kw or {}).get("cards", {}).get(str(cid)) if cid is not None else None
    if e and all(k in e for k in ("speed", "range", "dps")):
        return e
    return None


def _raw(y, x, dirp):
    return (y, x) if dirp > 0 else (1 - y, x)        # wie tracker.persp v4h: nur y spiegeln


def build(tr, kw):
    """Tracker -> Simulations-Einheiten + Abdeckung (Anteil Wert mit gemessenen Werten)"""
    us, tot, known = [], 0.0, 0.0
    for u in tr.units.values():
        if u.owner is None or u.yx is None:
            continue
        e = _vals(kw, u.card)
        t = KN.T(u.card) if u.card is not None else None
        tot += u.value
        su = SU(owner=u.owner, Y=u.yx[0] * L, X=u.yx[1] * W, hp=float(u.hp), mh=float(u.mh or 1),
                value=u.value, air=bool(t and t["air"]), hits_air=bool(t and t["hits_air"]),
                bldg=bool(t and t["bldg"]), speed=0.0, rng=1.0, dps=0.0)
        if e:
            su.speed, su.rng, su.dps = e["speed"], e["range"], e["dps"]
            known += u.value
        else:
            su.known = False
        us.append(su)
    for p in (0, 1):
        if p not in tr.dirs:
            continue
        tw = tr.towers_of(p)
        for key, b in tw.items():
            if tr.tower_frac(b) <= 0:
                continue
            y, x = _raw(*TOWER_POS[key], tr.dirs[p])
            kind = "K" if key == "K" else "P"
            te = (kw or {}).get("towers", {}).get(kind) or (kw or {}).get("towers", {}).get("P")
            active = key != "K" or tr.king_active(p)
            su = SU(owner=p, Y=y * L, X=x * W, hp=float(tr.tower_hp.get(b, 1)), mh=float(tr.tower_mh.get(b, 1)),
                    value=W_KING if key == "K" else W_PRINCESS, air=False, hits_air=True, bldg=False,
                    speed=0.0, rng=(te or {}).get("range", 7.5), dps=(te or {}).get("dps", 0.0) if active else 0.0)
            su.tower, su.kind = True, key
            us.append(su)
    cov = known / tot if tot > 0 else 1.0
    return us, cov


def add_play(tr, kw, us, p, cid, cell_yx):
    """Kandidaten-Zug als Einheiten einfuegen (aus Sicht von p: cell_yx) -> False wenn ungemessen"""
    e = _vals(kw, cid)
    if e is None or p not in tr.dirs:
        return False
    t = KN.T(cid)
    n = max(1, t["count"])
    cost = card_cost(cid) or 4
    y, x = _raw(cell_yx[0], cell_yx[1], tr.dirs[p])
    for i in range(n):
        dy = (i % 3 - 1) * 0.5 if n > 1 else 0.0
        dx = (i // 3 - (n // 3) / 2) * 0.5 if n > 1 else 0.0
        su = SU(owner=p, Y=y * L + dy, X=x * W + dx, hp=float(e.get("hp", 500)), mh=float(e.get("hp", 500)),
                value=cost / n, air=t["air"], hits_air=t["hits_air"], bldg=t["bldg"],
                speed=e["speed"], rng=e["range"], dps=e["dps"])
        su.wait = DEPLOY_S
        us.append(su)
    return True


def _can_hit(a, b):
    return not (b.air and not a.hits_air)


def run(us, horizon=6.0, dt=0.5):
    """simuliert in Schritten; aendert us"""
    steps = int(horizon / dt)
    for _ in range(steps):
        alive = [u for u in us if u.hp > 0]
        dmg = {}
        for a in alive:
            if a.wait > 0:
                a.wait -= dt
                continue
            if a.dps <= 0 and a.speed <= 0:
                continue
            tgt, td = None, 1e9
            for b in alive:
                if b.owner == a.owner or b.hp <= 0 or not _can_hit(a, b):
                    continue
                if a.bldg and not b.tower:
                    continue
                d = math.hypot(b.Y - a.Y, b.X - a.X) - (1.5 if b.tower else 0.0)
                if not b.tower and not a.tower and d > SIGHT:
                    continue
                if a.tower and d > a.rng:
                    continue
                if d < td:
                    tgt, td = b, d
            if tgt is None:
                continue
            if td <= a.rng:
                dmg[id(tgt)] = dmg.get(id(tgt), 0.0) + a.dps * dt
            elif a.speed > 0:
                step = min(a.speed * dt, td - a.rng)
                dd = math.hypot(tgt.Y - a.Y, tgt.X - a.X) or 1.0
                a.Y += (tgt.Y - a.Y) / dd * step
                a.X += (tgt.X - a.X) / dd * step
        for b in alive:
            h = dmg.get(id(b))
            if h:
                b.hp -= h
    return us


def score(us, p, mult=1.0):
    """Bilanz-aehnliche Wertung aus Sicht von p (Tuerme + Einheiten-Wert nach HP)"""
    s = 0.0
    for u in us:
        frac = max(0.0, u.hp / u.mh) if u.mh else 0.0
        v = u.value * frac
        s += v if u.owner == p else -v
    return s


def evaluate(tr, kw, p, cands, horizon=6.0, min_cov=0.6):
    """-> (Liste Vorteil je Kandidat oder None, Abdeckung). cands = [(cid, (y, x))] aus Sicht von p.
    Vorteil = Wertung(mit Zug) - Wertung(ohne Zug) - Elixierkosten/Tempo."""
    if not kw or p not in tr.dirs:
        return None, 0.0
    base_us, cov = build(tr, kw)
    if cov < min_cov:
        return None, cov
    m = tr.mult()
    base = score(run(_copy(base_us), horizon), p)
    out = []
    for cid, yx in cands:
        us = _copy(base_us)
        if KN.T(cid)["spell"] or not add_play(tr, kw, us, p, cid, yx):
            out.append(None)
            continue
        out.append(score(run(us, horizon), p) - base - (card_cost(cid) or 4) / m)
    return out, cov


def _copy(us):
    out = []
    for u in us:
        v = SU(**{a: getattr(u, a) for a in SU.__slots__})
        out.append(v)
    return out
