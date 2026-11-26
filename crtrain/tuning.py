# tuning.py -- Auto-Abstimmung der Profi-Regeln waehrend er spielt.
#
# Jedes Match bekommt leicht veraenderte Regel-Werte (um den aktuellen Mittelwert gestreut).
# Nach dem Match wird festgehalten: Werte + Ergebnis (Sieg/Niederlage + Bilanz).
# Alle 30 Matches schaut er: haengen hoehere/niedrigere Werte mit besseren Ergebnissen
# zusammen? Wenn ja (deutlich genug), wandert der Mittelwert ein Stueck in diese Richtung.
# Alles steht in tuning.json neben dem Modell; loeschen = zurueck auf Startwerte.
import json, os
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
PATH = os.path.join(HERE, "tuning.json")

# Name: (Startwert, min, max, Streuung)
PARAMS = {
    "spell_margin": (1.0, 0.0, 3.0, 0.4),    # Zauber lohnt ab Wert >= Kosten + das
    "def_y": (0.38, 0.25, 0.50, 0.04),       # so nah = sofort verteidigen
    "punish_bonus": (2.5, 0.0, 5.0, 0.6),    # Bonus fuers Bestrafen an der Bruecke
    "hold_diff": (3.0, 1.5, 6.0, 0.6),       # Gegner so viel mehr Elixier = zurueckhalten
    "rule_scale": (1.0, 0.4, 1.6, 0.15),     # Gewicht aller Profi-Regeln
    "dist_pen": (0.15, 0.05, 0.30, 0.04),    # Abzug je Kachel Abstand zur Bedrohung
    "sim_scale": (1.0, 0.3, 2.0, 0.2),       # Gewicht des Simulators
    "save_elx": (7.0, 4.0, 9.5, 0.6),        # ohne Bedrohung erst ab so viel Elixier von sich aus spielen
}
EVERY = 30
WINDOW = 90
MIN_R = 0.25


def load():
    try:
        d = json.load(open(PATH, encoding="utf-8"))
    except Exception:
        d = {}
    d.setdefault("mean", {k: v[0] for k, v in PARAMS.items()})
    for k, v in PARAMS.items():
        d["mean"].setdefault(k, v[0])
    d.setdefault("history", [])
    d.setdefault("since", 0)
    return d


def save(d):
    tmp = PATH + ".tmp"
    json.dump(d, open(tmp, "w", encoding="utf-8"), indent=1)
    os.replace(tmp, PATH)


def sample(d, rng, explore=True):
    """Werte fuer das naechste Match"""
    out = {}
    for k, (v0, lo, hi, sd) in PARAMS.items():
        m = d["mean"][k]
        out[k] = float(np.clip(m + (rng.normal(0, sd) if explore else 0.0), lo, hi))
    return out


def record(d, params, result, phi):
    """Match-Ergebnis festhalten; alle EVERY Matches nachjustieren -> Liste Aenderungen"""
    score = float(result) + max(-1.0, min(1.0, phi / 40.0))
    d["history"].append({"p": params, "s": score})
    d["history"] = d["history"][-500:]
    d["since"] += 1
    changes = []
    if d["since"] >= EVERY and len(d["history"]) >= EVERY:
        d["since"] = 0
        H = d["history"][-WINDOW:]
        s = np.array([h["s"] for h in H])
        for k, (v0, lo, hi, sd) in PARAMS.items():
            x = np.array([h["p"].get(k, d["mean"][k]) for h in H])
            if x.std() < 1e-6 or s.std() < 1e-6:
                continue
            r = float(np.corrcoef(x, s)[0, 1])
            if abs(r) >= MIN_R:
                old = d["mean"][k]
                d["mean"][k] = float(np.clip(old + np.sign(r) * 0.5 * sd, lo, hi))
                changes.append(f"{k} {old:.2f} -> {d['mean'][k]:.2f} (r={r:+.2f})")
    save(d)
    return changes
