# tracker.py -- EIN Spielzustand, Tick fuer Tick aufgebaut. Wird beim Datensatz-Bau
# (Replays, eigene Matches) UND live im Bot benutzt -> das Modell sieht im Training
# exakt dieselben Merkmale wie im Spiel.
#
# Was er aus den collect-Daten macht:
#   Tuerme (Besitzer, linke/rechte Spur, Koenig), Laufrichtung je Spieler, Zuege mit Karte,
#   Einheiten mit Karte / Wert / Fortschritt, Gegner-Elixier (gelesen oder geschaetzt),
#   Gegner-Deck und wahrscheinliche Gegner-Hand, eigene naechste Karte, Elixier-Tempo
#   (1x/2x/3x, gemessen), Koenig aktiv, Kronen, verschwendetes Elixier und die
#   Spielstand-Bilanz Phi (in Elixier) fuer die Bewertung.
import math
from collections import Counter, defaultdict

from cards import CARDS
import knowledge as _KN

# ---- Parameter (Elixier-Einheiten) -------------------------------------------------
BASE_REGEN = 1 / 2.8          # 1 Elixier pro 2.8 s bei normalem Tempo
START_ELIXIR = 5.0
W_PRINCESS, W_KING = 10.0, 20.0
KING_ACTIVE_W = 3.0           # aktiver gegnerischer Koenig = schlechter fuer uns
THREAT_K = 0.25               # Einheit an der gegnerischen Grundlinie zaehlt 1.25x
OUTCOME_WIN = 20.0            # Sieg/Niederlage am Ende
CROWN_W = 4.0                 # je Krone Unterschied
ATTACH_BEFORE, ATTACH_AFTER = 1.0, 1.8   # Sekunden: Einheiten gehoeren zu diesem Zug
OWN_BEFORE = 2.5         # eigene Hand wird manchmal erst 1-3 s spaeter gelesen -> so lange auf den eigenen Zug warten
USE_CID = False          # crmems 'cid' je Einheit ist unzuverlaessig (z.B. 'Furnace' fuer alles) -> aus

ANYWHERE_NAMES = {"Miner", "Goblin Drill", "Goblin Barrel", "Graveyard"}   # duerfen ueberall hin
ANYWHERE = {k for k, v in CARDS.items() if v[0] in ANYWHERE_NAMES}


def card_cost(cid, extra=None):
    if cid in CARDS:
        return CARDS[cid][1]
    return None


def card_role(cid):
    return CARDS[cid][2] if cid in CARDS else None


import json as _json, os as _os


def load_own_tower_mh():
    """eigene_tuerme.json: {"mh": [Koenig-HP, Prinzessin-HP]} -- deine Tuerme haben feste Max-HP
    (Turm-Level). Damit ist 'welche Tuerme sind meine' in eigenen Matches eindeutig."""
    p = _os.path.join(_os.path.dirname(_os.path.abspath(__file__)), "eigene_tuerme.json")
    try:
        return set(int(v) for v in _json.load(open(p, encoding="utf-8"))["mh"])
    except Exception:
        return set()


# ---- Geometrie ----------------------------------------------------------------------
def pos_key(e):
    return f"{e.get('pc')}:{e.get('po')}"


def _clip(v):
    return 0.0 if v < 0 else 1.0 if v > 1 else v


def unit_coords(e, norms):
    """Roh-Position -> (y, x) normiert 0..1 in ROH-Richtung, oder None"""
    pos = e.get("pos")
    if not pos or pos[1] is None:
        return None
    n = norms.get(pos_key(e)) or norms.get(str(e.get("pc")))
    if not n:
        return None
    ylo, yhi = n["y"]
    yn = (pos[1] - ylo) / (yhi - ylo) if yhi > ylo else 0.5
    xi = n.get("xi")
    if xi is None or n.get("x") is None or pos[xi] is None:
        xn = 0.5
    else:
        xlo, xhi = n["x"]
        xn = (pos[xi] - xlo) / (xhi - xlo) if xhi > xlo else 0.5
    return _clip(yn), _clip(xn)


def persp(yx, dirp):
    """Roh-normiert -> Sicht eines Spielers: y 0 = eigene Grundlinie, 1 = gegnerische"""
    y, x = yx
    return (y, x) if dirp > 0 else (1.0 - y, 1.0 - x)


def player_hand(tick, p):
    hs = tick.get("hands")
    if hs and p is not None and 0 <= p < len(hs) and hs[p]:
        return hs[p]
    return tick.get("hand") if tick.get("own") == p else None


# ---- Tracker -----------------------------------------------------------------------
class Unit:
    __slots__ = ("b", "mh", "hp", "owner", "card", "value", "born", "yx", "first_yx", "d", "play", "ecard")

    def __init__(self, b, mh, born):
        self.b, self.mh, self.hp, self.born = b, mh, mh, born
        self.owner = self.card = self.yx = self.first_yx = self.play = self.ecard = None
        self.value, self.d = 0.0, 0


class GameTracker:
    def __init__(self, norms, mh_card=None):
        self.norms = norms
        self.mh_card = mh_card or {}           # gelernte Zuordnung Max-HP -> Karte (Gegner im Live-Match)
        self.t0 = self.t = None
        self.n = 0
        self.units = {}                        # b -> Unit (lebend)
        self.dead_value = [0.0, 0.0]           # nur Statistik
        # Tuerme
        self.tw_seen = Counter()
        self.tw_ys = defaultdict(list)
        self.towers = []
        self.tower_mh = {}
        self.tower_hp = {}
        self.tower_side = {}                   # b -> Spieler
        self.tower_lane = {}                   # b -> 'lo' / 'hi' (Roh-x) fuer Prinzessinnen
        self.tower_votes = defaultdict(Counter)
        self.lane_votes = defaultdict(Counter)
        self.destroyed = set()
        # Spieler
        self.dirs = {}
        self.dir_votes = {0: Counter(), 1: Counter()}
        self.elx_read = [None, None]
        self.elx_est = [START_ELIXIR, START_ELIXIR]
        self.readable = [True, True]
        self.zero_since = [None, None]
        self.leak = [0.0, 0.0]
        self.inc_times = []                     # Zeitpunkte von +1-Schritten (Tempo-Messung)
        self.last_inc = [None, None]
        self.regen = BASE_REGEN
        self.hand = {0: None, 1: None}
        self.deck = {0: [], 1: []}
        self.last_played = {0: {}, 1: {}}      # Karte -> Zeit des letzten Zugs
        self.played = {0: [], 1: []}           # Reihenfolge gespielter Karten
        self.plays = []                        # alle Zuege: dict(t, p, card, cost, units[], first_yx)
        self.open_plays = []
        self.new_buffer = []                   # frische Einheiten ohne Zug (bis 1 s)
        self.value_per_hp = []                 # fuer nicht zuordenbare Einheiten
        self.last_opp_play = {0: None, 1: None}
        self.own = None                        # optional: eigener Spieler (live)
        self.own_hint = None                   # eigener Spieler laut Aufnahme/crmem
        self.own_tower_mh = load_own_tower_mh()  # Max-HP der eigenen Tuerme (eigene_tuerme.json)

    # ---------- Hilfen ----------
    def rel_t(self):
        return 0.0 if self.t is None else (self.t - self.t0) / 1000.0

    def mult(self):
        """Elixier-Tempo: 1x, 2x, 3x (gemessen). Vor ~1:50 Spielzeit gibt es kein doppeltes Elixier
        -> dort immer 1x (Messrauschen nach Zuegen/Neusuchen)"""
        m = self.regen / BASE_REGEN
        v = 1.0 if m < 1.5 else 2.0 if m < 2.5 else 3.0
        if self.rel_t() < 110.0:
            return 1.0
        return v

    def elx(self, p):
        if p < 2 and self.readable[p] and self.elx_read[p] is not None:
            return float(self.elx_read[p])
        return max(0.0, min(10.0, self.elx_est[p]))

    def yx_of(self, u, p):
        """Position einer Einheit aus Sicht von p, oder None"""
        if u.yx is None or p not in self.dirs:
            return None
        return persp(u.yx, self.dirs[p])

    def progress(self, u):
        """0 = eigene Grundlinie des Besitzers, 1 = gegnerische Grundlinie"""
        if u.owner is None:
            return 0.0
        yx = self.yx_of(u, u.owner)
        return yx[0] if yx else 0.0

    # ---------- Haupt-Update ----------
    def update(self, tk):
        t = tk["t"]
        if self.t0 is None:
            self.t0 = t
        dt = 0.0 if self.t is None else max(0.0, (t - self.t) / 1000.0)
        self.t = t
        self.n += 1
        ents = tk.get("ents") or []
        emap = {e["b"]: e for e in ents}

        if tk.get("own") is not None and tk.get("own") >= 0:
            self.own_hint = tk["own"]
        self._towers(ents, emap)
        self._elixir(tk.get("elx") or [], dt)
        self._hands_and_plays(tk)
        self._units(ents, emap)
        self._tower_votes(emap)
        for p in (0, 1):
            if self.elx(p) >= 10 - 1e-6:
                self.leak[p] += dt * self.regen
            if not self.readable[p]:
                self.elx_est[p] = min(10.0, self.elx_est[p] + dt * self.regen)
        self._prev_tick = tk

    # ---------- Tuerme ----------
    def _towers(self, ents, emap):
        if self.n <= 25:
            for e in ents:
                if e["mh"] >= 1000:
                    self.tw_seen[e["b"]] += 1
                    self.tower_mh[e["b"]] = e["mh"]
                    if e.get("pos") and e["pos"][1] is not None:
                        self.tw_ys[e["b"]].append(e["pos"][1])
            if self.n == 25:
                moved = {b for b, v in self.tw_ys.items() if max(v) - min(v) > 0.5}
                cand = [b for b, c in self.tw_seen.items() if c >= 20]
                if len(cand) > 6:                  # zu viele: erst die "bewegten" aussortieren (Position verrauscht!)
                    still = [b for b in cand if b not in moved]
                    if len(still) >= 6:
                        cand = still
                # die 6 mit den meisten Max-HP sind die Tuerme (ein Gebaeude wie X-Bow/Tesla kann auch
                # >= 1000 HP haben und still stehen) -> danach nach Adresse sortieren (3 + 3 je Seite)
                top = sorted(cand, key=lambda b: -self.tower_mh.get(b, 0))[:6]
                self.towers = sorted(top, key=lambda b: int(b, 16))
                for b in self.towers:          # Spur direkt aus der Position, falls vorhanden
                    yx = unit_coords(emap.get(b, {}), self.norms) if b in emap else None
                    if yx:
                        self.lane_votes[b]["lo" if yx[1] < 0.5 else "hi"] += 5
        pk = getattr(self, "pending_kill", None)
        if pk and self.towers:
            g, t0 = pk
            half0 = {b: (0 if i < 3 else 1) for i, b in enumerate(self.towers)}
            other_here = any(b in emap for b in self.towers if half0[b] != g)
            if not other_here:
                self.pending_kill = None       # andere Seite auch weg -> Aufraeumen am Ende
                self.ended = True
            elif self.t - t0 >= 3000:
                self.pending_kill = None       # andere Seite steht weiter -> Koenig ist gefallen
                for b in self.towers:
                    if half0[b] == g:
                        self.tower_hp[b] = 0
                        self.destroyed.add(b)
                self.ended = True
        gone = []
        for b in self.towers:
            if b in emap:
                if b not in self.destroyed:
                    self.tower_hp[b] = emap[b]["hp"]
            elif self.tower_hp.get(b, 1) > 0 and b not in self.destroyed and not getattr(self, "pending_kill", None):
                gone.append(b)
        if gone and not getattr(self, "ended", False):
            # Zerstoert zaehlt nur, wenn der Turm vorher wirklich fast leer war (<= 25 % HP). Am Match-Ende
            # raeumt das Spiel Tuerme mit voller HP weg -> das ist kein Zerstoeren. Faellt ein Koenig
            # (fast leer), gehen die Prinzessinnen seiner Seite mit -> alle 3 zerstoert, Match vorbei.
            half = {b: (0 if i < 3 else 1) for i, b in enumerate(self.towers)}
            kings = {}
            for b in self.towers:
                g = half[b]
                if g not in kings or self.tower_mh.get(b, 0) > self.tower_mh.get(kings[g], 0):
                    kings[g] = b
            frac = {b: self.tower_hp.get(b, 0) / max(1, self.tower_mh.get(b, 1)) for b in gone}
            king_fall = [g for g, k in kings.items() if k in gone and frac[k] <= 0.25]
            # Koenig mit mehr HP weg (Ticks fehlten kurz vor Schluss): nur EINE Seite verschwindet, die andere
            # steht noch -> wahrscheinlich doch gefallen. Erst bestaetigen, wenn die andere Seite 3 s stehen bleibt.
            for g, k in kings.items():
                if k in gone and g not in king_fall and not getattr(self, "pending_kill", None):
                    other = [b for b in self.towers if half[b] != g]
                    if any(b in emap for b in other):
                        self.pending_kill = (g, self.t)
                        gone = [b for b in gone if half[b] != g]
            for g in king_fall:
                for b in self.towers:
                    if half[b] == g and b not in self.destroyed:
                        self.tower_hp[b] = 0
                        self.destroyed.add(b)
                self.ended = True
            for b in gone:
                if b in self.destroyed:
                    continue
                if b not in kings.values() and frac[b] <= 0.25:
                    self.tower_hp[b] = 0       # Prinzessin fiel
                    self.destroyed.add(b)
                else:
                    self.ended = True          # mit HP verschwunden = Aufraeumen am Ende

    def _tower_votes(self, emap):
        if not self.towers:
            return
        prev = getattr(self, "_prev_thp", {})
        deep = Counter()
        deep_x = defaultdict(list)
        for u in self.units.values():
            if u.owner is not None and self.progress(u) > 0.7:
                deep[u.owner] += 1
                deep_x[u.owner].append(u.yx[1])
        for b in self.towers:
            h0, h1 = prev.get(b), self.tower_hp.get(b)
            if h0 is not None and h1 is not None and h1 < h0 and deep:
                tot = sum(deep.values())
                for q, n in deep.items():
                    self.tower_votes[b][1 - q] += n / tot
                    for x in deep_x[q]:
                        self.lane_votes[b]["lo" if x < 0.5 else "hi"] += 1 / max(1, len(deep_x[q]))
        self._prev_thp = dict(self.tower_hp)
        if self.n % 25 == 0 and not getattr(self, "_fixed", False):
            self._assign_towers()

    def _assign_towers(self):
        T = self.towers
        side = {}
        own = self.own if self.own is not None else self.own_hint
        if self.own_tower_mh and own is not None and own >= 0:
            mine = [b for b in T if self.tower_mh.get(b) in self.own_tower_mh]
            if len(mine) == 3:                  # eindeutig: eigene Tuerme an ihrem Max-HP erkannt
                self.tower_side = {b: (own if b in mine else 1 - own) for b in T}
                for b in T:
                    if self.lane_votes[b]:
                        self.tower_lane[b] = self.lane_votes[b].most_common(1)[0][0]
                return
        if len(T) == 6:                         # 3 + 3 am Stueck angelegt
            A, B = T[:3], T[3:]
            sc = sum(self.tower_votes[b][0] - self.tower_votes[b][1] for b in A) \
                - sum(self.tower_votes[b][0] - self.tower_votes[b][1] for b in B)
            tot = sum(sum(self.tower_votes[b].values()) for b in T)
            if tot and abs(sc) >= 0.25 * tot:
                pa = 0 if sc > 0 else 1
                side = {**{b: pa for b in A}, **{b: 1 - pa for b in B}}
        self.tower_side = side
        for b in T:
            if self.lane_votes[b]:
                self.tower_lane[b] = self.lane_votes[b].most_common(1)[0][0]

    def towers_of(self, p):
        """-> {'K': b, 'L': b, 'R': b} aus Sicht von p (links/rechts gespiegelt je Laufrichtung)"""
        mine = [b for b, s in self.tower_side.items() if s == p]
        if not mine:
            return {}
        k = max(mine, key=lambda b: self.tower_mh.get(b, 0))
        out = {"K": k}
        pr = [b for b in mine if b != k]
        dirp = self.dirs.get(p, 1)
        for b in pr:
            lane = self.tower_lane.get(b)
            if lane is None:
                continue
            left = (lane == "lo") if dirp > 0 else (lane == "hi")
            out["L" if left else "R"] = b
        rest = [b for b in pr if b not in out.values()]
        for key in ("L", "R"):                  # Spur unbekannt: nach Adresse auffuellen
            if key not in out and rest:
                out[key] = rest.pop(0)
        return out

    def tower_frac(self, b):
        if b is None:
            return 1.0
        m = self.tower_mh.get(b) or 1
        return max(0.0, self.tower_hp.get(b, m) / m)

    def king_active(self, p):
        tw = self.towers_of(p)
        if not tw:
            return False
        if self.tower_frac(tw.get("K")) < 0.999:
            return True
        return any(self.tower_frac(tw.get(k)) <= 0 for k in ("L", "R") if k in tw)

    def finalize(self):
        """Match-Ende: ein noch offener Koenigs-Fall (andere Seite stand bis zuletzt) zaehlt"""
        pk = getattr(self, "pending_kill", None)
        if pk and self.towers:
            g, _ = pk
            for i, b in enumerate(self.towers):
                if (0 if i < 3 else 1) == g:
                    self.tower_hp[b] = 0
                    self.destroyed.add(b)
            self.pending_kill = None

    def crowns(self, p):
        """Kronen, die Spieler p geholt hat (gegnerische Tuerme zerstoert)"""
        tw = self.towers_of(1 - p)
        if not tw:
            return 0
        if self.tower_frac(tw.get("K")) <= 0:
            return 3
        return sum(1 for k in ("L", "R") if k in tw and self.tower_frac(tw[k]) <= 0)

    # ---------- Elixier ----------
    def _elixir(self, elx, dt):
        for p in (0, 1):
            v = elx[p] if p < len(elx) else None
            if v is None or v < 0 or v > 10:
                if (p >= len(elx) or v is None or v < 0) and self.readable[p]:
                    self.readable[p] = False       # Objekt fehlt gerade -> ab hier mitzaehlen
                    if self.elx_read[p] is not None:
                        self.elx_est[p] = float(self.elx_read[p])
                continue
            prev = self.elx_read[p]
            self.elx_read[p] = v
            # klebt auf 0, waehrend der andere sich bewegt -> nicht lesbar (alte Objekte / Trainings-KI)
            if v == 0:
                self.zero_since[p] = self.zero_since[p] or self.t
                if (self.t - self.zero_since[p]) > 10000 and self.n > 50:
                    if self.readable[p]:
                        self.readable[p] = False
                        self.elx_est[p] = START_ELIXIR
            else:
                self.zero_since[p] = None
                if not self.readable[p] and p < len(elx):
                    self.readable[p] = True       # bewegt sich wieder
            # Tempo messen: +1-Schritte
            if prev is not None and v == prev + 1:
                lt = self.last_inc[p]
                if lt is not None:
                    gap = (self.t - lt) / 1000.0
                    if 0.4 < gap < 4.0:
                        self.inc_times.append(gap)
                        self.inc_times = self.inc_times[-12:]
                        if len(self.inc_times) >= 4:
                            g = sorted(self.inc_times)[len(self.inc_times) // 2]
                            self.regen = 1.0 / g
                self.last_inc[p] = self.t
            elif prev is not None and v < prev:
                self.last_inc[p] = self.t        # nach einem Zug neu messen

    # ---------- Haende und Zuege ----------
    def _hands_and_plays(self, tk):
        prev_tk = getattr(self, "_prev_tick", None)
        elx = tk.get("elx") or []
        pelx = (prev_tk or {}).get("elx") or []
        for p in (0, 1):
            h = player_hand(tk, p)
            h0 = self.hand[p]
            if h:
                for c in h:
                    if c not in self.deck[p]:
                        self.deck[p].append(c)
                self.hand[p] = list(h)
            card, cost = None, None
            if h and h0:
                gone = list((Counter(h0) - Counter(h)).elements())
                if len(gone) == 1:
                    card = gone[0]
                    cost = card_cost(card)
                    if cost is None and p < len(elx) and p < len(pelx) and pelx[p] is not None and elx[p] is not None:
                        cost = max(0, pelx[p] - elx[p])
            elif not h and self.readable[p] and p < len(elx) and p < len(pelx):
                a, b = pelx[p], elx[p]
                if a is not None and b is not None and 0 <= b < a:
                    cost = a - b              # Zug ohne lesbare Hand (Karte spaeter ueber Einheiten)
            if cost is not None or card is not None:
                self._new_play(p, card, cost or 0, inferred=False)

    def _new_play(self, p, card, cost, inferred):
        pl = {"t": self.t, "p": p, "card": card, "cost": cost, "units": [], "first_yx": None,
              "inferred": inferred}
        self.plays.append(pl)
        self.open_plays.append(pl)
        if card is not None:
            self.played[p].append(card)
            self.last_played[p][card] = self.t
            if card not in self.deck[p]:
                self.deck[p].append(card)
        if not self.readable[p]:
            self.elx_est[p] = max(0.0, self.elx_est[p] - (cost or 0))
        self.last_opp_play[p] = pl
        # frische Einheiten aus dem Puffer (erschienen kurz vor der Hand-Aenderung)
        for u in list(self.new_buffer):
            own = self.own if self.own is not None else self.own_hint
            win = OWN_BEFORE if (own is not None and p == own) else ATTACH_BEFORE
            if (self.t - u.born) / 1000.0 <= win and self._fits(u, p, card) and not self._full(pl):
                self._attach(u, pl)
                self.new_buffer.remove(u)
        return pl

    def _fits(self, u, p, card=None):
        """passt die Einheit zu Spieler p? (Laufrichtung oder Haelfte)"""
        if u.d and p in self.dirs:
            return u.d == self.dirs[p]
        yx = persp(u.yx, self.dirs[p]) if (u.yx is not None and p in self.dirs) else None
        if yx is not None:
            role = card_role(card) if card is not None else None
            return yx[0] < 0.55 or role == "spell" or card in ANYWHERE
        return True

    def _own_known(self):
        own = self.own if self.own is not None else self.own_hint
        return own is not None and own >= 0 and bool(self.hand.get(own))

    def _full(self, pl):
        """hat der Zug schon so viele Einheiten, wie die Karte bringt? (verhindert, dass gleichzeitig
        erscheinende GEGNER-Einheiten an einen eigenen Zug geklebt werden)"""
        if pl["card"] is None:
            return False
        n = _KN.COUNT.get(CARDS[pl["card"]][0], 1) if pl["card"] in CARDS else 1
        return len(pl["units"]) >= n + (1 if n >= 3 else 0)

    def _attach(self, u, pl):
        pl["units"].append(u.b)
        u.play = pl
        u.owner = pl["p"]
        if pl["card"] is None and u.ecard is not None:
            pl["card"] = u.ecard                   # Zug ohne lesbare Hand: Karte aus dem Speicher
            if card_cost(u.ecard) is not None and not pl["cost"]:
                pl["cost"] = card_cost(u.ecard)
            self.played[pl["p"]].append(u.ecard)
            self.last_played[pl["p"]][u.ecard] = pl["t"]
            if u.ecard not in self.deck[pl["p"]]:
                self.deck[pl["p"]].append(u.ecard)
        u.card = pl["card"] if pl["card"] is not None else u.ecard
        n = len(pl["units"])
        for b in pl["units"]:
            if b in self.units:
                self.units[b].value = (pl["cost"] or 0) / n
        if pl["first_yx"] is None and u.yx is not None:
            pl["first_yx"] = u.yx
        if u.d:
            self.dir_votes[pl["p"]][u.d] += 1
            self._update_dirs()

    def _update_dirs(self):
        for p in (0, 1):
            if self.dir_votes[p]:
                d = self.dir_votes[p].most_common(1)[0][0]
                self.dirs[p] = d
                self.dirs.setdefault(1 - p, -d)
        if 0 in self.dirs and 1 in self.dirs and self.dirs[0] == self.dirs[1]:
            # widerspruechlich -> der mit mehr Stimmen gewinnt
            a = sum(self.dir_votes[0].values()); b = sum(self.dir_votes[1].values())
            if a >= b:
                self.dirs[1] = -self.dirs[0]
            else:
                self.dirs[0] = -self.dirs[1]

    def preset(self, tower_side, tower_lane, dirs):
        """Ergebnis eines ersten Durchlaufs fest vorgeben (keine Spruenge in der Bilanz,
        wenn die Turm-Zuordnung erst mitten im Match klar wird)"""
        self.tower_side = dict(tower_side)
        self.tower_lane = dict(tower_lane)
        self._fixed = True
        for p, d in dirs.items():
            self.dirs[p] = d
            self.dir_votes[p][d] += 1000

    def set_own(self, own, dirp=None):
        """live: eigener Spieler (und ggf. Laufrichtung) von aussen gesetzt"""
        self.own = own
        if dirp:
            self.dirs[own] = dirp
            self.dirs[1 - own] = -dirp
            self.dir_votes[own][dirp] += 50

    # ---------- Einheiten ----------
    def _units(self, ents, emap):
        tset = set(self.towers)
        alive = set()
        for e in ents:
            b = e["b"]
            if b in tset or (self.n <= 25 and e["mh"] >= 1000 and b in self.tw_seen):
                continue
            alive.add(b)
            u = self.units.get(b)
            if u is None or u.mh != e["mh"]:
                u = Unit(b, e["mh"], self.t)
                self.units[b] = u
                self.new_buffer.append(u)
            u.hp = e["hp"]
            if USE_CID and u.card is None and e.get("cid") is not None:
                try:
                    ci = int(e["cid"])
                    if ci in CARDS or 26000000 <= ci < 29000000:
                        u.ecard = ci               # Karte direkt aus dem Speicher (collect "cid")
                except (TypeError, ValueError):
                    pass
            yx = unit_coords(e, self.norms)
            if yx is not None:
                u.yx = yx
                if u.first_yx is None:
                    u.first_yx = yx
                    if u.play is not None and u.play["first_yx"] is None:
                        u.play["first_yx"] = yx
            d = e.get("d") or 0
            if d and not u.d:
                u.d = d
                if u.play is not None:
                    self.dir_votes[u.play["p"]][d] += 1
                    self._update_dirs()
            if u.owner is None and u.d and self.dirs:
                inv = {v: k for k, v in self.dirs.items()}
                u.owner = inv.get(u.d)
        # tote Einheiten entfernen
        for b in [b for b in self.units if b not in alive]:
            u = self.units.pop(b)
            if u.owner is not None:
                self.dead_value[u.owner] += u.value
            if u in self.new_buffer:
                self.new_buffer.remove(u)
        # offene Zuege: neue Einheiten im Zeitfenster zuordnen
        now = self.t
        for u in list(self.new_buffer):
            if u not in self.new_buffer:
                continue                       # inzwischen von einem anderen Zug mitgenommen
            age = (now - u.born) / 1000.0
            cands = [pl for pl in self.open_plays if -ATTACH_BEFORE <= (u.born - pl["t"]) / 1000.0 <= ATTACH_AFTER
                     and self._fits(u, pl["p"], pl["card"]) and not self._full(pl)]
            if cands:
                pl = min(cands, key=lambda q: abs(u.born - q["t"]))
                self._attach(u, pl)
                if u in self.new_buffer:
                    self.new_buffer.remove(u)
            elif age > (OWN_BEFORE + 0.4 if self._own_known() else ATTACH_BEFORE + 0.4):
                # kein Zug dazu: Nachkomme (Huetten-Goblin, Golemite ...) oder Zug ohne lesbare Daten
                if u in self.new_buffer:
                    self.new_buffer.remove(u)
                self._orphan(u)
        self.open_plays = [pl for pl in self.open_plays if (now - pl["t"]) / 1000.0 <= ATTACH_AFTER + 0.5]
        # Wert je HP lernen (fuer Nachkommen)
        for u in self.units.values():
            if u.play is not None and u.mh and u.value and len(self.value_per_hp) < 400:
                self.value_per_hp.append(u.value / u.mh)

    def _orphan(self, u):
        k = sorted(self.value_per_hp)[len(self.value_per_hp) // 2] if self.value_per_hp else 1 / 400.0
        u.value = u.mh * k
        own = self.own if self.own is not None else self.own_hint
        if u.owner is None and own is not None and own >= 0 and self.hand.get(own):
            # eigenes Match mit lesbarer eigener Hand: jeder eigene Zug ist bekannt -> eine Einheit ohne
            # eigenen Zug gehoert dem Gegner (sicherer als Laufrichtung/Positionen)
            u.owner = 1 - own
        if u.owner is None and u.d and self.dirs:
            inv = {v: k2 for k2, v in self.dirs.items()}
            u.owner = inv.get(u.d)
        # Zug eines Spielers ohne lesbare Hand/Elixier (Gegner im Live-Match): ueber Max-HP schaetzen
        if u.card is None and u.ecard is not None:
            u.card = u.ecard
        own = self.own if self.own is not None else self.own_hint
        hand_unreliable = player_hand(getattr(self, "_prev_tick", {}) or {}, u.owner) is None or \
            (own is not None and u.owner == 1 - own)     # Gegner-Hand im eigenen Match: oft altes Objekt
        if u.owner is not None and not self.readable[u.owner] and hand_unreliable:
            guess = u.ecard if u.ecard is not None else self.mh_card.get(str(u.mh))
            if guess is not None and (self.t - (self.last_opp_play[u.owner] or {"t": -1e9})["t"]) / 1000.0 > 1.0:
                pl = self._new_play(u.owner, int(guess), card_cost(int(guess)) or 0, inferred=True)
                self._attach(u, pl)

    # ---------- Wissen ueber Karten ----------
    def likely_hand(self, p):
        """(Karten, die p wahrscheinlich auf der Hand hat, Anzahl unbekannt)"""
        if self.hand[p]:
            return list(self.hand[p]), 0
        deck = self.deck[p]
        last4 = self.played[p][-4:]
        cand = [c for c in deck if c not in last4]
        cand = cand[:4]
        return cand, 4 - len(cand)

    def next_card(self, p):
        """eigene naechste Karte (aus dem Kartenzyklus), oder None"""
        h = self.hand[p]
        deck = self.deck[p]
        if not h or len(deck) < 8:
            return None
        queue = [c for c in deck if c not in h]
        never = [c for c in queue if c not in self.last_played[p]]
        if len(never) == 1:
            return never[0]
        if never:
            return None
        return min(queue, key=lambda c: self.last_played[p][c])

    # ---------- Bilanz ----------
    def phi(self, p):
        """Spielstand-Bilanz aus Sicht von p in Elixier (hoeher = besser fuer p)"""
        o = 1 - p
        T = 0.0
        for s, sgn in ((p, 1), (o, -1)):
            tw = self.towers_of(s)
            for key, b in tw.items():
                T += sgn * (W_KING if key == "K" else W_PRINCESS) * self.tower_frac(b)
        U = 0.0
        for u in self.units.values():
            if u.owner is None or not u.mh:
                continue
            v = u.value * max(0.0, u.hp / u.mh) * (1 + THREAT_K * self.progress(u))
            U += v if u.owner == p else -v
        m = self.mult()
        E = (self.elx(p) - self.elx(o)) / m
        L = -(self.leak[p] - self.leak[o]) / m
        K = KING_ACTIVE_W * (int(self.king_active(p)) - int(self.king_active(o)))
        return T + U + E + L + K

    def outcome(self, p):
        """Ergebnis am Match-Ende aus Sicht von p in Elixier (Sieg/Niederlage + Kronen)"""
        c_p, c_o = self.crowns(p), self.crowns(1 - p)
        res = (c_p > c_o) - (c_p < c_o)
        return OUTCOME_WIN * res + CROWN_W * (c_p - c_o), res
