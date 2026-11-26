# buttons.py -- Menue-Buttons per Bilderkennung finden (nur fuers Menue, nicht fuers Spiel).
#
# Vorlage aufnehmen:  python calibrate.py button ok        (am Ergebnis-Bildschirm)
#                     python calibrate.py button kaempfen  (im Hauptmenue)
# play.py sucht dann vor jedem Menue-Tipp den Button im aktuellen Screenshot, auch wenn
# er mal an einer anderen Stelle sitzt. Braucht OpenCV:  pip install opencv-python
import os, subprocess, time
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
TPL_DIR = os.path.join(HERE, "buttons")
SCALE = 0.5                 # Suche auf halber Aufloesung (schneller, robust genug)
THRESH = 0.80               # Mindest-Aehnlichkeit 0..1

try:
    import cv2
except ImportError:          # ohne OpenCV: play.py nimmt die aufgenommenen Koordinaten
    cv2 = None


def screenshot(adb):
    """aktueller Bildschirm als BGR-Bild (oder None)"""
    if cv2 is None:
        return None
    raw = subprocess.run([adb, "exec-out", "screencap", "-p"], capture_output=True).stdout
    if not raw:
        return None
    img = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_COLOR)
    return img


def save_template(img, x, y, name, w=240, h=120):
    """Ausschnitt um den Tipp-Punkt als Vorlage speichern (mehrere pro Name erlaubt)"""
    os.makedirs(TPL_DIR, exist_ok=True)
    H, W = img.shape[:2]
    x0, y0 = max(0, x - w // 2), max(0, y - h // 2)
    x1, y1 = min(W, x0 + w), min(H, y0 + h)
    crop = img[y0:y1, x0:x1]
    k = 0
    while os.path.exists(os.path.join(TPL_DIR, f"{name}_{k}.png")):
        k += 1
    path = os.path.join(TPL_DIR, f"{name}_{k}.png")
    cv2.imwrite(path, crop)
    # Tipp-Punkt relativ zur Vorlage merken (falls am Rand abgeschnitten)
    with open(path + ".txt", "w") as f:
        f.write(f"{x - x0} {y - y0}\n")
    return path


def _templates(name):
    out = []
    if cv2 is None or not os.path.isdir(TPL_DIR):
        return out
    for fn in sorted(os.listdir(TPL_DIR)):
        if fn.startswith(name + "_") and fn.endswith(".png"):
            t = cv2.imread(os.path.join(TPL_DIR, fn), cv2.IMREAD_GRAYSCALE)
            try:
                ox, oy = map(int, open(os.path.join(TPL_DIR, fn + ".txt")).read().split())
            except Exception:
                ox, oy = t.shape[1] // 2, t.shape[0] // 2
            out.append((fn, t, ox, oy))
    return out


def have(name):
    return bool(_templates(name))


def find(img, name):
    """-> (x, y, score, vorlage) des besten Treffers oder None"""
    if img is None:
        return None
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    small = cv2.resize(gray, None, fx=SCALE, fy=SCALE, interpolation=cv2.INTER_AREA)
    best = None
    for fn, t, ox, oy in _templates(name):
        ts = cv2.resize(t, None, fx=SCALE, fy=SCALE, interpolation=cv2.INTER_AREA)
        if ts.shape[0] > small.shape[0] or ts.shape[1] > small.shape[1]:
            continue
        res = cv2.matchTemplate(small, ts, cv2.TM_CCOEFF_NORMED)
        _, score, _, loc = cv2.minMaxLoc(res)
        if best is None or score > best[2]:
            best = (int(loc[0] / SCALE + ox), int(loc[1] / SCALE + oy), float(score), fn)
    return best


def tap_button(adb, name, tap, timeout=15.0, live=True):
    """Button suchen und tippen. True = gefunden+getippt, False = nicht gefunden."""
    t_end = time.time() + timeout
    while time.time() < t_end:
        hit = find(screenshot(adb), name)
        if hit and hit[2] >= THRESH:
            x, y, sc, fn = hit
            if live:
                tap(x, y)
            print(f"  [bild] {name} gefunden bei ({x}, {y}), Aehnlichkeit {sc:.2f}{'' if live else '  (DRY_RUN)'}")
            return True
        time.sleep(1.0)
    return False
