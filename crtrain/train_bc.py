#!/usr/bin/env python3
# train_bc.py (v2) -- lernt aus eigenen Matches + Replays mit Bewertung.
#
#   python train_bc.py dataset -o model --epochs 40
#
# Verfahren (Offline-Reinforcement-Learning, "Advantage-Weighted Regression" mit
# n-Step-Kritiker):
#   Ziel(s)  = Bilanz-Aenderung der naechsten 8 s + gamma^dt * V(Folgezustand)
#              (am Match-Ende: + Sieg/Niederlage statt V)
#   Vorteil  = Ziel - V(s)            "lief der Zug besser als in dieser Lage ueblich?"
#   Politik  lernt Zuege mit Gewicht exp(Vorteil / beta) -> gute Zuege werden haeufiger
#   Kritiker lernt V(s) -> Ziel (mit eingefrorener Kopie pro Epoche, stabiler)
# Eigene Matches zaehlen mehr als Replays (Gewicht kommt aus build_dataset).
# Vorhandenes Modell gleichen Namens wird weitertrainiert (alter Stand -> modelle\).
#
# Gespeichert wird die BESTE Epoche (Pruefungs-Wert = spielen? + Slot + Zelle +-1), nicht die letzte.
# Beim Weitertrainieren zaehlt das Start-Modell als "Epoche 0": macht das Training die Politik nur
# schlechter, bleiben deren Gewichte. Weitertrainieren startet mit Lernraten-Anlauf (1 Epoche),
# weil Adam ohne gespeicherten Zustand sonst im ersten Schritt jedes Gewicht um ~lr verschiebt.
import json, argparse, os, shutil, time
import numpy as np

from model import Net
from features import FEAT_DIM
from cards import register_all


def batches(n, bs, rng):
    idx = rng.permutation(n)
    for i in range(0, n, bs):
        yield idx[i:i + bs]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("dataset")
    ap.add_argument("-o", "--out", default="model")
    ap.add_argument("--epochs", type=int, default=40)
    ap.add_argument("--lr", type=float, default=1e-3)
    ap.add_argument("--batch", type=int, default=256)
    ap.add_argument("--beta", type=float, default=0.0, help="AWR-Temperatur (0 = automatisch, -1 = aus)")
    ap.add_argument("--warmup", type=int, default=8, help="Epochen nur Nachahmen + Kritiker")
    ap.add_argument("--fresh", action="store_true", help="nicht weitertrainieren, von Null anfangen")
    args = ap.parse_args()

    d = np.load(args.dataset + ".npz")
    dmeta = json.load(open(args.dataset + "_meta.json"))
    if dmeta.get("feat_dim") != FEAT_DIM:
        raise SystemExit("Datensatz passt nicht zu dieser Version -- build_dataset.py neu laufen lassen")
    register_all(dmeta.get("extra_cards"))
    D = {k: d[k] for k in d.files}
    n = len(D["X"])

    net = Net(dmeta["card_vocab"])
    prev = None
    if not args.fresh and os.path.exists(args.out + ".npz"):
        try:
            prev, pmeta = Net.load(args.out)
            if pmeta.get("untrained"):
                prev = None
                print("Start-Modell (noch ungelernt) -> lerne von Null aus den eigenen Matches")
            elif dmeta.get("nur_selbst") and not pmeta.get("nur_selbst"):
                prev = None
                print("NUR SELBSTSPIEL: altes Modell hat aus Replays gelernt -> fange von Null an")
        except Exception:
            print("vorhandenes Modell ist ein altes Format -> fange von Null an")
    if prev is not None:
        moved = net.warm_from(prev)
        print(f"Weitertrainieren auf '{args.out}' ({moved}/{len(net.vocab)} Karten-Einbettungen uebernommen)")
    else:
        net.mu = D["X"].mean(0).astype(np.float32)
        sd = D["X"].std(0); sd[sd < 1e-3] = 1.0
        net.sd = sd.astype(np.float32)
    D["ids"] = net.ids(D["hand"])

    # Aufteilung nach Episoden (kein Durchsickern zwischen Training und Pruefung)
    rng = np.random.default_rng(0)
    eps = np.unique(D["ep"])
    val_eps = set(rng.choice(eps, max(1, len(eps) // 10), replace=False).tolist()) if len(eps) > 1 else set()
    is_val = np.array([e in val_eps for e in D["ep"]])
    tr_idx, va_idx = np.where(~is_val)[0], np.where(is_val)[0]
    if len(va_idx) == 0:
        va_idx = tr_idx[: max(1, len(tr_idx) // 10)]
    print(f"Samples {n} (Training {len(tr_idx)}, Pruefung {len(va_idx)}) | eigene Matches: "
          f"{int(D['own'][D['y_play'] == 1].sum())} Zuege | Merkmale {FEAT_DIM}")
    R = D["R"]
    print(f"Bewertung je Sample: O {R.mean():+.2f} +- {R.std():.2f} Elixier (8 s), "
          f"Match-Enden im Datensatz: {int((D['D'] == 0).sum())}")

    def sub(ix):
        return {k: D[k][ix] for k in ("X", "sf", "ids", "slot_legal", "cell_mask", "y_play", "y_slot", "y_cell", "AF")}

    def pol_score(m):
        """Pruefungs-Wert der Politik: Mittel aus spielen?, Slot, Zelle +-1 (fehlend = 0)"""
        vals = [m["play"], m["slot"], m["cell1"]]
        return float(np.mean([v if np.isfinite(v) else 0.0 for v in vals]))

    def snapshot():
        return {"p": {k: v.copy() for k, v in net.p.items()}, "mu": net.mu.copy(), "sd": net.sd.copy()}

    best, best_ep, best_score = None, None, -1.0
    if prev is not None:
        t0 = np.clip(0.5 * (R + D["D"] * np.clip(net.value(D["Xn"]), -80, 80)) + 0.5 * D["G"], -80, 80).astype(np.float32)
        m0 = evaluate(net, D, va_idx, t0)
        best, best_ep, best_score = snapshot(), 0, pol_score(m0)
        print(f"Start-Modell (Epoche 0): Pruefung spielen? {m0['play']:.2f}  Slot {m0['slot']:.2f}  "
              f"Zelle {m0['cell']:.2f} / +-1 {m0['cell1']:.2f}  -> Wert {best_score:.3f}")
    n_batches = (len(tr_idx) + args.batch - 1) // args.batch
    warm_steps = n_batches if prev is not None else 0     # Lernraten-Anlauf nur beim Weitertrainieren
    step_i = 0

    for ep in range(1, args.epochs + 1):
        # eingefrorene Kopie des Kritikers fuer die Ziele dieser Epoche
        # Ziel = halb n-Step mit Kritiker (Bootstrap), halb echte Rueckgabe bis Match-Ende (Anker,
        # verhindert, dass sich der Kritiker selbst aufschaukelt); begrenzt auf +-80 Elixier
        boot = R + D["D"] * np.clip(net.value(D["Xn"]), -80, 80)
        target = np.clip(0.5 * boot + 0.5 * D["G"], -80, 80).astype(np.float32)
        V = net.value(D["X"])
        A = target - V
        if args.beta >= 0 and ep > args.warmup:
            pol = D["w_pol"] > 0
            beta = args.beta if args.beta > 0 else max(1.0, float(np.std(A[pol])) if pol.any() else 1.0)
            aw = np.clip(np.exp(np.clip(A / beta, -10, 10)), 0.05, 20.0)
            aw = aw / aw[pol].mean() if pol.any() else aw
            # Anker: anfangs halb Nachahmen (stabil bei wenig Daten), mit vielen eigenen Matches weniger
            anchor = max(0.2, 0.5 - dmeta.get("n_own_matches", 0) / 400.0)
            aw = (anchor + (1 - anchor) * aw).astype(np.float32)
            mode = f"AWR b={beta:.1f}"
        else:
            aw = np.ones(n, np.float32)
            mode = "Nachahmen"
        w_pol = (D["w_pol"] * aw).astype(np.float32)
        losses = []
        for b in batches(len(tr_idx), args.batch, rng):
            ix = tr_idx[b]
            step_i += 1
            lr = args.lr * min(1.0, step_i / warm_steps) if warm_steps else args.lr
            losses.append(net.step(sub(ix), lr, w_pol[ix], D["w_val"][ix], target[ix].astype(np.float32),
                                   w_q=D["w_q"][ix]))
        m = evaluate(net, D, va_idx, target)
        sc = pol_score(m)
        mark = ""
        if sc > best_score:
            best, best_ep, best_score, mark = snapshot(), ep, sc, "  * beste bisher"
        if ep == 1 or ep % 5 == 0 or ep == args.epochs or mark:
            lp = np.mean([l["play"] for l in losses]); lv = np.mean([l["value"] for l in losses])
            print(f"Epoche {ep:3d}  {mode:<11} Verlust spielen {lp:.3f} Kritiker {lv:.2f} | Pruefung: "
                  f"spielen? {m['play']:.2f} (Basis {m['base']:.2f})  Slot {m['slot']:.2f} (Zufall {m['slot_rand']:.2f}, n={m['n_slot']})  "
                  f"Zelle {m['cell']:.2f} / +-1 {m['cell1']:.2f} (n={m['n_cell']})  Kritiker r={m['vr']:+.2f}  "
                  f"Zugbewerter r={m['qr']:+.2f} Vorteil r={m['qa']:+.2f} (n={m['n_q']})  Wert {sc:.3f}{mark}")

    # beste Epoche zurueckholen
    if best is not None:
        net.p, net.mu, net.sd = best["p"], best["mu"], best["sd"]
        if best_ep == 0:
            print(f"Keine Epoche besser als das Start-Modell (Wert {best_score:.3f}) -> Start-Gewichte bleiben")
        else:
            print(f"Beste Epoche: {best_ep} (Wert {best_score:.3f}) -> wird gespeichert")

    # alten Stand sichern, dann speichern
    if os.path.exists(args.out + ".npz"):
        vdir = os.path.join(os.path.dirname(os.path.abspath(args.out)), "modelle")
        os.makedirs(vdir, exist_ok=True)
        stamp = os.path.basename(args.out) + time.strftime("_%Y%m%d_%H%M%S", time.localtime(os.path.getmtime(args.out + ".npz")))
        shutil.copy(args.out + ".npz", os.path.join(vdir, stamp + ".npz"))
        if os.path.exists(args.out + "_meta.json"):
            shutil.copy(args.out + "_meta.json", os.path.join(vdir, stamp + "_meta.json"))
        print(f"alter Stand gesichert: modelle/{stamp}")
    meta = {k: dmeta[k] for k in ("feat_dim", "n_cells", "x_bins", "y_bins", "norms", "extra_cards",
                                  "horizon_s", "gamma", "feature_version", "play_logit_shift", "n_spell_cells",
                                  "sim_r", "n_sim", "sim_sd", "nur_selbst") if k in dmeta}
    m = evaluate(net, D, va_idx, target)
    meta["q_adv_r"] = 0.0 if not np.isfinite(m["qa"]) else m["qa"]
    qm = D["w_q"] > 0
    if qm.any():
        A = (net.qvalue(D["X"][qm], D["AF"][qm]) - net.value(D["X"][qm]))
        meta["q_adv_sd"] = float(max(0.5, A.std()))
    meta["n_q"] = int(qm.sum())
    meta["n_own_matches"] = dmeta.get("n_own_matches", 0)
    print(f"Zugbewerter: Pruefung Vorteil r={meta['q_adv_r']:+.2f} -> "
          f"{'wird live genutzt' if meta['q_adv_r'] >= 0.15 else 'noch zu ungenau, live nur schwach gewichtet'}")
    meta["best_epoch"] = best_ep
    meta["trained"] = time.strftime("%Y-%m-%d %H:%M:%S")
    meta["n_samples"] = int(n)
    net.save(args.out, meta)
    print(f"-> {args.out}.npz + {args.out}_meta.json")


def evaluate(net, D, ix, target):
    from model import _softmax
    X = net.norm(D["X"][ix])
    h2 = net.trunk(X)[3]
    lp, u, z, ls, _ = net.heads(h2, D["sf"][ix], D["ids"][ix], D["slot_legal"][ix])
    v = net.critic(X)[4]
    yp, ys, yc = D["y_play"][ix], D["y_slot"][ix], D["y_cell"][ix]
    out = {"play": float((lp.argmax(1) == yp).mean()), "base": float(max(yp.mean(), 1 - yp.mean()))}
    ms = (ys >= 0) & D["slot_legal"][ix].any(1)
    out["n_slot"] = int(ms.sum())
    out["slot"] = float((ls[ms].argmax(1) == ys[ms]).mean()) if ms.any() else float("nan")
    out["slot_rand"] = float(np.mean(1.0 / D["slot_legal"][ix][ms].sum(1))) if ms.any() else float("nan")
    mc = (yc >= 0) & (ys >= 0)
    out["n_cell"] = int(mc.sum())
    if mc.any():
        zc = z[np.where(mc)[0], ys[mc]]
        _, _, _, lc = net.place_logits(h2[mc], zc, D["cell_mask"][ix][mc])
        pred = lc.argmax(1)
        out["cell"] = float((pred == yc[mc]).mean())
        py, px = np.divmod(pred, 9); ty, tx = np.divmod(yc[mc], 9)
        out["cell1"] = float(((np.abs(py - ty) <= 1) & (np.abs(px - tx) <= 1)).mean())
    else:
        out["cell"] = out["cell1"] = float("nan")
    t = target[ix]
    out["vr"] = float(np.corrcoef(v, t)[0, 1]) if t.std() > 1e-6 and v.std() > 1e-9 else float("nan")
    qm = D["w_q"][ix] > 0
    out["n_q"] = int(qm.sum())
    out["qr"] = out["qa"] = float("nan")
    if qm.sum() >= 5:
        q = net.qnet(X[qm], D["AF"][ix][qm])[5]
        tq, vq = t[qm], v[qm]
        if tq.std() > 1e-6 and q.std() > 1e-9:
            out["qr"] = float(np.corrcoef(q, tq)[0, 1])
            a1, a2 = q - vq, tq - vq
            if a1.std() > 1e-9 and a2.std() > 1e-9:
                out["qa"] = float(np.corrcoef(a1, a2)[0, 1])
    return out


if __name__ == "__main__":
    main()