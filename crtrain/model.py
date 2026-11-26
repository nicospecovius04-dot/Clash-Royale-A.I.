# model.py -- das Netz des Bots (reines numpy, laeuft ueberall).
#
#   Zustand (FEAT_DIM) -> 256 -> 128 (ReLU) = h
#   * spielen?   h -> 2
#   * welcher Slot: Zeiger-Kopf. Jede Handkarte bekommt einen Vektor z_k aus ihren
#     Merkmalen + einer gelernten Karten-Einbettung; Wertung = (h Wq) . z_k
#     -> funktioniert mit JEDEM Deck, nicht nur mit gelernten Kartenklassen
#   * wohin:     [h, z_gewaehlt] -> 64 -> 144 Zellen (9 x 16), nur erlaubte Zellen
#   * Kritiker:  eigenes Netz, Zustand -> 1 (erwartete Bilanz in Elixier)
#   * Zugbewerter (v3): eigenes Netz, [Zustand, Zug-Merkmale] -> 1  ("was bringt GENAU dieser Zug?")
#     -> live werden mehrere Kandidaten-Zuege damit durchgerechnet (Suche eine Ebene tief)
import json
import os
import numpy as np

from features import FEAT_DIM, SLOT_FEAT, N_CELLS, AF_DIM

EMB = 16
NEG = -1e9


def _softmax(z):
    z = z - z.max(axis=-1, keepdims=True)
    e = np.exp(z)
    return e / e.sum(axis=-1, keepdims=True)


class Net:
    def __init__(self, card_vocab, seed=0):
        r = np.random.default_rng(seed)
        he = lambda a, b: (r.standard_normal((a, b)) * np.sqrt(2.0 / a)).astype(np.float32)
        self.vocab = [int(c) for c in card_vocab]
        V = len(self.vocab) + 1                         # letzte Zeile = unbekannte Karte
        self.p = {
            "W1": he(FEAT_DIM, 256), "b1": np.zeros(256, np.float32),
            "W2": he(256, 128), "b2": np.zeros(128, np.float32),
            "Wp": he(128, 2) * 0.1, "bp": np.zeros(2, np.float32),
            "Wq": he(128, EMB) * 0.1, "Bm": he(SLOT_FEAT, EMB) * 0.5, "bs": np.zeros(SLOT_FEAT, np.float32),
            "E": (r.standard_normal((V, EMB)) * 0.1).astype(np.float32),
            "Wh": he(128 + EMB, 64), "bh": np.zeros(64, np.float32),
            "Wc": he(64, N_CELLS) * 0.1, "bc": np.zeros(N_CELLS, np.float32),
            # Kritiker: eigenes kleines Netz (teilt nichts mit der Politik -> schaukelt sich nicht auf)
            "V1": he(FEAT_DIM, 128), "c1": np.zeros(128, np.float32),
            "V2": he(128, 64), "c2": np.zeros(64, np.float32),
            "V3": he(64, 1) * 0.1, "c3": np.zeros(1, np.float32),
            # Zugbewerter
            "Q1": he(FEAT_DIM + AF_DIM, 128), "q1": np.zeros(128, np.float32),
            "Q2": he(128, 64), "q2": np.zeros(64, np.float32),
            "Q3": he(64, 1) * 0.1, "q3": np.zeros(1, np.float32),
        }
        self.mu = np.zeros(FEAT_DIM, np.float32)
        self.sd = np.ones(FEAT_DIM, np.float32)
        self.m = {k: np.zeros_like(v) for k, v in self.p.items()}
        self.v = {k: np.zeros_like(v) for k, v in self.p.items()}
        self.t = 0

    # ---------- Hilfen ----------
    def ids(self, cards):
        """Karten-IDs -> Einbettungs-Index (unbekannt = letzte Zeile)"""
        idx = {c: i for i, c in enumerate(self.vocab)}
        unk = len(self.vocab)
        return np.asarray([[idx.get(int(c), unk) if c is not None and c >= 0 else unk for c in row]
                           for row in cards], np.int64)

    def norm(self, X):
        return ((X - self.mu) / self.sd).astype(np.float32)

    # ---------- Vorwaerts ----------
    def trunk(self, Xn):
        P = self.p
        a1 = Xn @ P["W1"] + P["b1"]; h1 = np.maximum(0, a1)
        a2 = h1 @ P["W2"] + P["b2"]; h2 = np.maximum(0, a2)
        return a1, h1, a2, h2

    def slot_z(self, sf, ids):
        return np.einsum("bks,sd->bkd", sf, self.p["Bm"]) + self.p["E"][ids]

    def heads(self, h2, sf, ids, slot_legal):
        P = self.p
        lp = h2 @ P["Wp"] + P["bp"]
        u = h2 @ P["Wq"]
        z = self.slot_z(sf, ids)
        ls = np.einsum("bd,bkd->bk", u, z) + np.einsum("bks,s->bk", sf, P["bs"])
        ls = np.where(slot_legal, ls, NEG)
        return lp, u, z, ls, None

    def place_logits(self, h2, zc, cell_mask):
        P = self.p
        c = np.concatenate([h2, zc], axis=1)
        ah = c @ P["Wh"] + P["bh"]; hh = np.maximum(0, ah)
        lc = hh @ P["Wc"] + P["bc"]
        return c, ah, hh, np.where(cell_mask, lc, NEG)

    def critic(self, Xn):
        P = self.p
        b1 = Xn @ P["V1"] + P["c1"]; g1 = np.maximum(0, b1)
        b2 = g1 @ P["V2"] + P["c2"]; g2 = np.maximum(0, b2)
        return b1, g1, b2, g2, (g2 @ P["V3"] + P["c3"])[:, 0]

    def qnet(self, Xn, AF):
        P = self.p
        I = np.concatenate([Xn, AF], axis=1)
        b1 = I @ P["Q1"] + P["q1"]; g1 = np.maximum(0, b1)
        b2 = g1 @ P["Q2"] + P["q2"]; g2 = np.maximum(0, b2)
        return I, b1, g1, b2, g2, (g2 @ P["Q3"] + P["q3"])[:, 0]

    def qvalue(self, X, AF):
        out = []
        for i in range(0, len(X), 2048):
            out.append(self.qnet(self.norm(X[i:i + 2048]), AF[i:i + 2048])[5])
        return np.concatenate(out) if out else np.zeros(0, np.float32)

    def value(self, X):
        out = []
        for i in range(0, len(X), 2048):
            out.append(self.critic(self.norm(X[i:i + 2048]))[4])
        return np.concatenate(out) if out else np.zeros(0, np.float32)

    # ---------- Lernschritt ----------
    def step(self, B, lr, w_pol, w_val, target, c_val=0.5, wd=1e-4, w_q=None):
        loss, g = self.grad(B, w_pol, w_val, target, c_val)
        if w_q is not None and w_q.sum() > 0:
            loss["q"] = self.qgrad(B, w_q, target, g)
        self.adam(g, lr, wd)
        return loss

    def qgrad(self, B, w_q, target, g, c_q=0.5):
        """Zugbewerter: Q(s, a) -> Ziel, nur fuer Samples mit bekanntem Zug (w_q > 0)"""
        P = self.p
        m = w_q > 0
        X = self.norm(B["X"][m]); AF = B["AF"][m]; t = target[m]
        I, b1, g1, b2, g2, q = self.qnet(X, AF)
        w = w_q[m] / w_q[m].sum()
        dq = c_q * 2 * (q - t) * w
        g["Q3"] = g2.T @ dq[:, None]; g["q3"] = np.array([dq.sum()], np.float32)
        d2 = (dq[:, None] @ P["Q3"].T) * (b2 > 0)
        g["Q2"] = g1.T @ d2; g["q2"] = d2.sum(0)
        d1 = (d2 @ P["Q2"].T) * (b1 > 0)
        g["Q1"] = I.T @ d1; g["q1"] = d1.sum(0)
        return float((w * (q - t) ** 2).sum())

    def grad(self, B, w_pol, w_val, target, c_val=0.5):
        """B: dict mit X, sf, ids, slot_legal, cell_mask, y_play, y_slot, y_cell.
        w_pol: Gewicht je Sample fuer die Politik (Vorteil x Quelle), w_val: fuer den Kritiker."""
        P = self.p
        X = self.norm(B["X"]); n = len(X)
        a1, h1, a2, h2 = self.trunk(X)
        lp, u, z, ls, _ = self.heads(h2, B["sf"], B["ids"], B["slot_legal"])
        cb1, cg1, cb2, cg2, v = self.critic(X)
        ys, yc, yp = B["y_slot"].copy(), B["y_cell"].copy(), B["y_play"]
        bad = (ys >= 0) & ~B["slot_legal"][np.arange(n), np.maximum(ys, 0)]
        ys[bad] = -1
        badc = (yc >= 0) & ~B["cell_mask"][np.arange(n), np.maximum(yc, 0)]
        yc[badc] = -1
        hs = ys >= 0
        zc = np.zeros((n, z.shape[2]), np.float32)
        zc[hs] = z[np.where(hs)[0], ys[hs]]
        c, ah, hh, lc = self.place_logits(h2, zc, B["cell_mask"])
        g = {k: np.zeros_like(val) for k, val in P.items()}
        loss = {}
        # spielen?
        sp = _softmax(lp)
        wp = w_pol / max(1e-6, w_pol.sum())
        loss["play"] = float(-(wp * np.log(sp[np.arange(n), yp] + 1e-9)).sum())
        dlp = sp.copy(); dlp[np.arange(n), yp] -= 1; dlp *= wp[:, None]
        # Slot
        dls = np.zeros_like(ls)
        m = hs & (w_pol > 0)
        if m.any():
            ss = _softmax(ls[m]); wm = w_pol[m] / w_pol[m].sum()
            loss["slot"] = float(-(wm * np.log(ss[np.arange(m.sum()), ys[m]] + 1e-9)).sum())
            d = ss.copy(); d[np.arange(m.sum()), ys[m]] -= 1; dls[m] = d * wm[:, None]
            dls[~B["slot_legal"]] = 0.0          # gesperrte Slots bekommen keinen Gradienten
        # Zelle
        dlc = np.zeros_like(lc)
        mc = (yc >= 0) & (w_pol > 0)
        if mc.any():
            sc = _softmax(lc[mc]); wm = w_pol[mc] / w_pol[mc].sum()
            loss["cell"] = float(-(wm * np.log(sc[np.arange(mc.sum()), yc[mc]] + 1e-9)).sum())
            d = sc.copy(); d[np.arange(mc.sum()), yc[mc]] -= 1; dlc[mc] = d * wm[:, None]
            dlc[~B["cell_mask"]] = 0.0
        # Kritiker
        wv = w_val / max(1e-6, w_val.sum())
        loss["value"] = float((wv * (v - target) ** 2).sum())
        dv = c_val * 2 * (v - target) * wv
        # --- rueckwaerts ---
        g["Wc"] = hh.T @ dlc; g["bc"] = dlc.sum(0)
        dah = (dlc @ P["Wc"].T) * (ah > 0)
        g["Wh"] = c.T @ dah; g["bh"] = dah.sum(0)
        dc = dah @ P["Wh"].T
        dh2 = dc[:, :h2.shape[1]].copy()
        dz = dls[:, :, None] * u[:, None, :]
        dzc = dc[:, h2.shape[1]:]
        if hs.any():
            idx = np.where(hs)[0]
            dz[idx, ys[hs]] += dzc[hs]
        du = np.einsum("bk,bkd->bd", dls, z)
        g["Wq"] = h2.T @ du
        dh2 += du @ P["Wq"].T
        g["Bm"] = np.einsum("bks,bkd->sd", B["sf"], dz)
        np.add.at(g["E"], B["ids"].reshape(-1), dz.reshape(-1, dz.shape[2]))
        g["bs"] = np.einsum("bks,bk->s", B["sf"], dls)
        g["Wp"] = h2.T @ dlp; g["bp"] = dlp.sum(0)
        dh2 += dlp @ P["Wp"].T
        # Kritiker rueckwaerts (eigenes Netz)
        g["V3"] = cg2.T @ dv[:, None]; g["c3"] = np.array([dv.sum()], np.float32)
        dcb2 = (dv[:, None] @ P["V3"].T) * (cb2 > 0)
        g["V2"] = cg1.T @ dcb2; g["c2"] = dcb2.sum(0)
        dcb1 = (dcb2 @ P["V2"].T) * (cb1 > 0)
        g["V1"] = X.T @ dcb1; g["c1"] = dcb1.sum(0)
        da2 = dh2 * (a2 > 0)
        g["W2"] = h1.T @ da2; g["b2"] = da2.sum(0)
        da1 = (da2 @ P["W2"].T) * (a1 > 0)
        g["W1"] = X.T @ da1; g["b1"] = da1.sum(0)
        return loss, g

    def adam(self, g, lr, wd=1e-4):
        P = self.p
        self.t += 1
        b1, b2 = 0.9, 0.999
        for k in P:
            gk = g[k] + (wd * P[k] if k.startswith("W") else 0)
            np.clip(gk, -5, 5, out=gk)
            self.m[k] = b1 * self.m[k] + (1 - b1) * gk
            self.v[k] = b2 * self.v[k] + (1 - b2) * gk * gk
            mh = self.m[k] / (1 - b1 ** self.t)
            vh = self.v[k] / (1 - b2 ** self.t)
            P[k] -= (lr * mh / (np.sqrt(vh) + 1e-8)).astype(np.float32)

    # ---------- Speichern / Laden ----------
    def save(self, path, meta):
        np.savez_compressed(path + ".npz", mu=self.mu, sd=self.sd, **self.p)
        meta = dict(meta); meta["card_vocab"] = self.vocab; meta["model_version"] = 3
        json.dump(meta, open(path + "_meta.json", "w"), indent=1)

    @staticmethod
    def load(path):
        meta = json.load(open(path + "_meta.json"))
        if meta.get("model_version") != 3 or meta.get("feat_dim") != FEAT_DIM:
            raise ValueError("altes Modellformat")
        net = Net(meta["card_vocab"])
        w = np.load(path + ".npz")
        for k in net.p:
            if k in w.files and w[k].shape == net.p[k].shape:
                net.p[k] = w[k].astype(np.float32)
        net.mu, net.sd = w["mu"].astype(np.float32), w["sd"].astype(np.float32)
        return net, meta

    def warm_from(self, old):
        """Gewichte eines aelteren Netzes uebernehmen (Karten-Einbettung per Karten-ID)"""
        moved = 0
        for k in self.p:
            if k == "E":
                continue
            if old.p[k].shape == self.p[k].shape:
                self.p[k] = old.p[k].copy()
        oi = {c: i for i, c in enumerate(old.vocab)}
        for j, cid in enumerate(self.vocab):
            if cid in oi:
                self.p["E"][j] = old.p["E"][oi[cid]]; moved += 1
        self.p["E"][-1] = old.p["E"][-1]
        self.mu, self.sd = old.mu.copy(), old.sd.copy()
        return moved


class Policy:
    """Entscheidung live: spielen? welcher Slot? wohin?"""

    def __init__(self, path):
        if not os.path.exists(path + ".npz"):
            raise FileNotFoundError(path + ".npz")
        self.net, self.meta = Net.load(path)

    def decide(self, x, sf, hand, slot_legal):
        net = self.net
        ids = net.ids([[c if c is not None else -1 for c in (hand or [None] * 4)]])
        xn = net.norm(x[None, :])
        h2 = net.trunk(xn)[3]
        lp, u, z, ls, _ = net.heads(h2, sf[None], ids, slot_legal[None])
        v = float(net.critic(xn)[4][0])
        return _softmax(lp)[0], (_softmax(ls)[0] if slot_legal.any() else np.zeros(4)), z[0], h2, v

    def place(self, h2, z_slot, cell_mask):
        _, _, _, lc = self.net.place_logits(h2, z_slot[None, :], cell_mask[None, :])
        return _softmax(lc)[0]

    def q(self, x, AF):
        """Zugbewerter fuer mehrere Kandidaten im selben Zustand -> erwartete Bilanz je Zug"""
        xn = self.net.norm(np.repeat(x[None, :], len(AF), axis=0))
        return self.net.qnet(xn, np.asarray(AF, np.float32))[5]
