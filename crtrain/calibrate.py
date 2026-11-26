#!/usr/bin/env python3
# calibrate.py -- Tipp-Koordinaten direkt vom Handy aufnehmen (kein Raten von Pixeln).
#
#   python calibrate.py match   (im Match / Trainingslager: Screenshot am PC, Punkte mit der Maus klicken)
#   python calibrate.py menu    (Menue: Tipp-Folgen "Match starten" und "Match-Ende wegklicken")
#   python calibrate.py button ok        (Bilderkennung: OK-Button als Vorlage, am Ergebnis-Bildschirm)
#   python calibrate.py button kaempfen  (Bilderkennung: Kaempfen-Button, im Hauptmenue)
#
# Liest deine Finger-Tipps per `adb shell getevent` mit, rechnet sie in Bildschirm-
# Pixel um (so wie `adb shell input tap` sie erwartet) und speichert calib.json.
# play.py laedt calib.json automatisch.
import sys, re, json, time, threading, subprocess, os

ADB = r"C:\platform-tools\adb.exe"
OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "calib.json")
BACKUP = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "calib.json")  # C:\crbot\calib.json


def save_cal(cal):
    """speichern + Sicherung eine Ebene hoeher (ueberlebt Entpacken/Ersetzen von crtrain)"""
    for p in (OUT, BACKUP):
        try:
            json.dump(cal, open(p, "w", encoding="utf-8"), indent=1)
        except Exception:
            pass


def adb(*a):
    return subprocess.run([ADB, *a], capture_output=True, text=True).stdout


def screen_size():
    """Display-Groesse, in der `input tap` rechnet (Override hat Vorrang)."""
    txt = adb("shell", "wm", "size")
    phys = re.search(r"Physical size:\s*(\d+)x(\d+)", txt)
    over = re.search(r"Override size:\s*(\d+)x(\d+)", txt)
    m = over or phys
    if not m:
        sys.exit(f"Bildschirmgroesse nicht lesbar: {txt!r}")
    return int(m.group(1)), int(m.group(2))


def touch_ranges():
    """Rohwert-Bereich des Touchscreens (getevent -lp) -> (xmax, ymax, device)"""
    txt = adb("shell", "getevent", "-lp")
    dev, best = None, None
    for ln in txt.splitlines():
        md = re.match(r"add device \d+:\s*(\S+)", ln)
        if md:
            dev, xm, ym = md.group(1), None, None
        mx = re.search(r"ABS_MT_POSITION_X\s*:.*max (\d+)", ln)
        my = re.search(r"ABS_MT_POSITION_Y\s*:.*max (\d+)", ln)
        if mx:
            xm = int(mx.group(1))
        if my:
            ym = int(my.group(1))
            if dev and xm:
                best = (xm, ym, dev)
    if not best:
        sys.exit("Touchscreen nicht gefunden (getevent -lp). Ist das Handy per adb verbunden?")
    return best


class TapReader:
    """liest `getevent -lt` und meldet jeden Finger-Hoch als (x_px, y_px, zeit)"""

    def __init__(self, xmax, ymax, w, h, dev):
        self.sx, self.sy = w / (xmax + 1), h / (ymax + 1)
        self.w, self.h, self.xmax, self.ymax = w, h, xmax, ymax
        self.map = None          # (swap, invx, invy) nach Eck-Kalibrierung
        self.raw = []
        self.taps, self.lock = [], threading.Lock()
        self.x = self.y = None
        self.p = subprocess.Popen([ADB, "shell", "getevent", "-lt", dev], stdout=subprocess.PIPE,
                                  stderr=subprocess.DEVNULL, text=True, bufsize=1)
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        # getevent meldet nur GEAENDERTE Achsen -> letzte Werte behalten (nicht loeschen),
        # und ein Tipp zaehlt nur einmal: Finger runter ... Finger hoch.
        down = False
        for ln in self.p.stdout:
            m = re.search(r"(ABS_MT_POSITION_X|ABS_MT_POSITION_Y|ABS_MT_TRACKING_ID|BTN_TOUCH)\s+(\S+)", ln)
            if not m:
                continue
            key, val = m.group(1), m.group(2)
            if key == "ABS_MT_POSITION_X":
                self.x = int(val, 16)
            elif key == "ABS_MT_POSITION_Y":
                self.y = int(val, 16)
            elif (key == "ABS_MT_TRACKING_ID" and val.lower() != "ffffffff") or (key == "BTN_TOUCH" and val == "DOWN"):
                down = True
            elif (key == "ABS_MT_TRACKING_ID" and val.lower() == "ffffffff") or (key == "BTN_TOUCH" and val == "UP"):
                if down and self.x is not None and self.y is not None:
                    now = time.time()
                    with self.lock:
                        if not self.taps or now - self.taps[-1][2] > 0.25:     # Doppelmeldung entprellen
                            self.raw.append((self.x, self.y))
                            sx, sy = self.to_screen(self.x, self.y)
                            self.taps.append((sx, sy, now))
                down = False

    def to_screen(self, rx, ry):
        """Roh-Touch -> Bildschirm-Pixel; beruecksichtigt vertauschte/gespiegelte Achsen"""
        fx, fy = rx / (self.xmax + 1), ry / (self.ymax + 1)
        if self.map:
            swap, invx, invy = self.map
            if swap:
                fx, fy = fy, fx
            if invx:
                fx = 1 - fx
            if invy:
                fy = 1 - fy
        return round(fx * self.w), round(fy * self.h)

    def calibrate_axes(self):
        """drei Eck-Tipps -> Achsen-Ausrichtung des Touchscreens (vertauscht / gespiegelt)"""
        pts = []
        for text in ("GANZ OBEN LINKS", "GANZ OBEN RECHTS", "GANZ UNTEN LINKS"):
            print(f"  Achsen pruefen: tippe {text} in die Bildschirmecke ...")
            self.wait_tap(); pts.append(self.raw[-1])
        (ax, ay), (bx, by), (cx, cy) = pts
        nx = lambda v: v / (self.xmax + 1)
        ny = lambda v: v / (self.ymax + 1)
        # oben links -> oben rechts = Bildschirm-x waechst
        hx, hy = nx(bx) - nx(ax), ny(by) - ny(ay)
        # oben links -> unten links = Bildschirm-y waechst
        vx, vy = nx(cx) - nx(ax), ny(cy) - ny(ay)
        swap = abs(hy) > abs(hx)             # waagerecht am Bildschirm = Roh-y -> Achsen vertauscht
        if swap:
            invx, invy = hy < 0, vx < 0
        else:
            invx, invy = hx < 0, vy < 0
        self.map = (bool(swap), bool(invx), bool(invy))
        desc = [s for s, f in (("vertauscht", swap), ("x gespiegelt", invx), ("y gespiegelt", invy)) if f]
        print(f"  Achsen: {', '.join(desc) if desc else 'normal'}")
        return self.map

    def wait_tap(self):
        n = len(self.taps)
        while len(self.taps) == n:
            time.sleep(0.05)
        return self.taps[-1]

    def stop(self):
        self.p.terminate()


# ---------------------------------------------------------------------------
# PC-Klick-Modus: Screenshot vom Handy am PC anzeigen, Punkte mit der MAUS anklicken.
# Screenshot-Pixel = genau die Pixel, die `adb shell input tap` erwartet -> keine
# Probleme mit gedrehten/gespiegelten Touch-Achsen.
def click_points(prompts, title="Kalibrierung"):
    import buttons
    cv2 = buttons.cv2
    if cv2 is None:
        sys.exit("OpenCV fehlt:  pip install opencv-python")
    img = buttons.screenshot(ADB)
    if img is None:
        sys.exit("Screenshot fehlgeschlagen (adb exec-out screencap)")
    H, W = img.shape[:2]
    scale = min(1.0, 900.0 / H)                     # passt auf jeden Monitor
    pts, state = [], {"img": img}

    def redraw():
        view = cv2.resize(img, None, fx=scale, fy=scale)
        for i, (x, y) in enumerate(pts):
            cv2.circle(view, (int(x * scale), int(y * scale)), 7, (0, 0, 255), 2)
            cv2.putText(view, str(i + 1), (int(x * scale) + 9, int(y * scale) - 6),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 0, 255), 2)
        txt = prompts[len(pts)] if len(pts) < len(prompts) else "fertig - Taste druecken"
        cv2.rectangle(view, (0, 0), (view.shape[1], 28), (0, 0, 0), -1)
        cv2.putText(view, f"{len(pts) + 1 if len(pts) < len(prompts) else ''} {txt}", (6, 20),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.5, (255, 255, 255), 1)
        cv2.imshow(title, view)

    def on_mouse(ev, x, y, flags, param):
        if ev == cv2.EVENT_LBUTTONDOWN and len(pts) < len(prompts):
            pts.append((int(x / scale), int(y / scale)))
            print(f"  {len(pts)}. {prompts[len(pts) - 1]}: ({pts[-1][0]}, {pts[-1][1]})")
            redraw()
        elif ev == cv2.EVENT_RBUTTONDOWN and pts:       # Rechtsklick = letzten Punkt zuruecknehmen
            pts.pop(); redraw()

    cv2.namedWindow(title)
    cv2.setMouseCallback(title, on_mouse)
    print("Fenster: Punkte mit LINKSKLICK setzen, RECHTSKLICK nimmt den letzten zurueck.")
    redraw()
    while len(pts) < len(prompts):
        if cv2.waitKey(50) == 27:                      # Esc = abbrechen
            cv2.destroyAllWindows(); sys.exit("abgebrochen")
        if cv2.getWindowProperty(title, cv2.WND_PROP_VISIBLE) < 1:
            sys.exit("Fenster geschlossen -- abgebrochen")
    cv2.waitKey(800)
    cv2.destroyAllWindows()
    return pts, img


def check_match(pts, slots):
    probs = []
    if not all(s[1] > pts["y_bot"] for s in slots):
        probs.append("Kartenslots liegen nicht unter der untersten Spielfeld-Reihe")
    if not all(slots[i][0] < slots[i + 1][0] for i in range(3)):
        probs.append("Kartenslots nicht von links nach rechts")
    if not pts["y_top"] < pts["y_bot"]:
        probs.append("oberste Reihe liegt nicht ueber der untersten")
    if not pts["x0"] < pts["x1"]:
        probs.append("linke Kante liegt nicht links von der rechten")
    return probs


def load():
    for p in (OUT, BACKUP):
        try:
            return json.load(open(p, encoding="utf-8"))
        except Exception:
            pass
    return {}


def main():
    mode = sys.argv[1] if len(sys.argv) > 1 else ""
    if mode == "match":                 # Standard: am PC mit der Maus (zuverlaessig)
        print("Im Match/Trainingslager: Screenshot wird geholt ...")
        p, _ = click_points(["LINKE Spielfeldkante (ganz aussen, Hoehe deiner Prinzessin-Tuerme)",
                             "RECHTE Spielfeldkante",
                             "UNTERE Kante: hinterste Reihe bei dir (hinter deinem Koenig, Mitte)",
                             "OBERE Kante: hinterste Reihe beim Gegner (hinter seinem Koenig, Mitte)",
                             "Karte 1 (links) - Mitte", "Karte 2", "Karte 3", "Karte 4 (rechts)"])
        pts = {"x0": p[0][0], "x1": p[1][0], "y_bot": p[2][1], "y_top": p[3][1]}
        slots = [list(q) for q in p[4:8]]
        probs = check_match(pts, slots)
        print(f"   Spielfeld {pts}\n   Karten {slots}")
        if probs:
            print("ACHTUNG, das sieht falsch aus:\n   - " + "\n   - ".join(probs) + "\n   -> nochmal starten")
            return
        cal = load(); cal["arena_px"] = pts; cal["card_slots_px"] = slots
        save_cal(cal)
        print(f"Plausibel: Spielfeld und Kartenslots passen zusammen.\n-> {OUT}")
        return
    if mode == "button" and "--touch" not in sys.argv:   # Standard: Button am PC anklicken
        import buttons
        name = sys.argv[2] if len(sys.argv) > 2 else "ok"
        print(f"Bildschirm mit dem Button '{name}' muss am Handy offen sein. Screenshot wird geholt ...")
        p, img = click_points([f"auf den Button '{name}' klicken"], title=f"Button {name}")
        x, y = p[0]
        path = buttons.save_template(img, x, y, name)
        hit = buttons.find(img, name)
        print(f"  Vorlage gespeichert: {path}  (Selbsttest: gefunden bei {hit[:2]}, Aehnlichkeit {hit[2]:.2f})")
        return
    if mode == "match-touch":           # alter Weg: am Handy tippen
        mode = "match"
    if mode == "button":
        import buttons
        if buttons.cv2 is None:
            sys.exit("OpenCV fehlt:  pip install opencv-python")
        name = sys.argv[2] if len(sys.argv) > 2 else "ok"
        w, h = screen_size()
        xmax, ymax, dev = touch_ranges()
        tr = TapReader(xmax, ymax, w, h, dev)
        tm = load().get("touch_map")
        if tm:
            tr.map = tuple(tm)
        else:
            tr.calibrate_axes()
        try:
            input(f"Bildschirm mit dem Button '{name}' offen? Enter -> Screenshot ...")
            img = buttons.screenshot(ADB)
            if img is None:
                sys.exit("Screenshot fehlgeschlagen (adb exec-out screencap)")
            print(f"  Screenshot {img.shape[1]}x{img.shape[0]}. Jetzt am Handy auf den Button '{name}' tippen ...")
            x, y, _ = tr.wait_tap()
        finally:
            tr.stop()
        path = buttons.save_template(img, x, y, name)
        hit = buttons.find(img, name)
        print(f"  Vorlage gespeichert: {path}  (Selbsttest: gefunden bei {hit[:2]}, Aehnlichkeit {hit[2]:.2f})")
        print("  Tipp: sitzt der Button mal woanders oder sieht anders aus, einfach nochmal aufnehmen -- "
              "mehrere Vorlagen pro Button sind erlaubt.")
        return
    if mode not in ("match", "menu"):
        sys.exit(__doc__ if __doc__ else "Nutzung: python calibrate.py match | menu")
    w, h = screen_size()
    xmax, ymax, dev = touch_ranges()
    print(f"Bildschirm {w}x{h}, Touch-Rohbereich {xmax}x{ymax} ({dev})")
    tr = TapReader(xmax, ymax, w, h, dev)
    cal = load()
    cal["screen"] = [w, h]
    try:
        cal["touch_map"] = list(tr.calibrate_axes())
        if mode == "match":
            print("\nIm Match/Trainingslager. KEINE Karte ausgewaehlt lassen, dann der Reihe nach tippen:")
            pts = {}
            for key, text in [("x0", "linke Spielfeldkante (irgendwo auf Hoehe deiner Tuerme)"),
                              ("x1", "rechte Spielfeldkante"),
                              ("y_bot", "unterste Reihe, auf die du Truppen setzen kannst (vor deinem Koenigsturm)"),
                              ("y_top", "oberste Reihe des Spielfelds (hinter dem gegnerischen Koenigsturm)")]:
                print(f"  -> tippe: {text}")
                x, y, _ = tr.wait_tap()
                pts[key] = x if key in ("x0", "x1") else y
                print(f"     ok ({x}, {y})")
            cal["arena_px"] = pts
            slots = []
            for i in range(4):
                print(f"  -> tippe: Kartenslot {i + 1} (von links)")
                x, y, _ = tr.wait_tap()
                slots.append([x, y])
                print(f"     ok ({x}, {y})")
            cal["card_slots_px"] = slots
            print("\nTipp: jetzt die Karte wieder abwaehlen (nochmal auf den Slot tippen).")
            # Plausibel? Karten liegen UNTER dem Spielfeld, nebeneinander von links nach rechts
            probs = []
            if not all(s[1] > pts["y_bot"] for s in slots):
                probs.append("Kartenslots liegen nicht unter der untersten Spielfeld-Reihe")
            if not all(slots[i][0] < slots[i + 1][0] for i in range(3)):
                probs.append("Kartenslots nicht von links nach rechts")
            if not pts["y_top"] < pts["y_bot"]:
                probs.append("oberste Reihe liegt nicht ueber der untersten")
            if not pts["x0"] < pts["x1"]:
                probs.append("linke Kante liegt nicht links von der rechten")
            if probs:
                print("\nACHTUNG, das sieht falsch aus:")
                for pr in probs:
                    print("   - " + pr)
                print("   -> bitte nochmal: python calibrate.py match")
            else:
                print("\nPlausibel: Spielfeld und Kartenslots passen zusammen.")
            print(f"   Spielfeld {pts}\n   Karten {slots}")
        else:
            for key, text in [("start_sequence", "vom HAUPTMENUE bis das Match startet (z.B. Kaempfen, ggf. Bestaetigen)"),
                              ("end_sequence", "am MATCH-ENDE bis du wieder im Hauptmenue bist (z.B. OK) -- jeden Button EINMAL")]:
                print(f"\nFolge '{key}': tippe am Handy die Buttons {text}.")
                input("  Bereit? Enter druecken, dann am Handy tippen ...")
                start = len(tr.taps)
                input("  Fertig? Enter druecken.")
                seq, prev = [], None
                for x, y, t in tr.taps[start:]:
                    if seq and abs(x - seq[-1][0]) < 40 and abs(y - seq[-1][1]) < 40:
                        continue          # gleicher Button mehrfach / Wischer -> einmal reicht
                    wait = 0.0 if prev is None else max(1.0, min(10.0, t - prev))
                    seq.append([x, y, round(wait, 1)])
                    prev = t
                cal[key] = seq
                print(f"  gespeichert: {seq}")
    finally:
        tr.stop()
    save_cal(cal)
    print(f"\n-> {OUT}")


if __name__ == "__main__":
    main()
