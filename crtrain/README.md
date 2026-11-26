# crtrain — Clash-Royale-Bot per Imitation (Top-Ladder-Replays)

```
Handy (S7, root)                          PC (Windows, Python + numpy)
crmem2 collect  ── JSONL ──► adb pull ──► build_dataset.py ──► train_bc.py ──► model
crmem2 collect  ── Live-Stream ───────────────────────────────► play.py ──► adb input tap
```

Kein Termux nötig: Sammeln läuft in C (crmem), Hirn + Training in Python auf dem PC.

---

## 1. Einmalig: crmem bauen + aufs Handy

```
C:\android-ndk\toolchains\llvm\prebuilt\windows-x86_64\bin\clang.exe --target=aarch64-linux-android24 -O2 -o C:\crbot\crmem C:\crbot\crmem.c
cd C:\platform-tools
adb push C:\crbot\crmem /data/local/tmp/crmem2
adb shell su -c "chmod 755 /data/local/tmp/crmem2 && mkdir -p /sdcard/crbot_data"
```

**Check (CR offen, im Match oder Replay):**
```
adb shell su -c "/data/local/tmp/crmem2 com.supercell.clashroyale players"
```
Erwartet: `Player-Objekte: 2`, im eigenen Match einer mit `<- eigene Hand lesbar`.

**Karten-Erkennung aus dem Speicher prüfen** (Replay, eine Einheit läuft, Base aus `ents`):
```
adb shell su -c "/data/local/tmp/crmem2 com.supercell.clashroyale cardof <base>"
```
Erwartet z.B. `Tiefe 1: [+0x..] +0x.. S -> 26000000 Knight`. Beim `collect` erscheinen
die gelernten Muster als `[karte] neues Muster: ...` auf stderr.
**Wenn nur 1 (eigener Spieler):** Gegner-Suche im Detail anzeigen:
```
adb shell su -c "/data/local/tmp/crmem2 com.supercell.clashroyale plref"
```
Sucht Objekte, die auf deinen Spieler zeigen, und prüft deren Nachbar-Pointer auf ein
zweites Objekt mit gleichem Speicher-Layout (Score in %). `players` und `collect` nutzen
das automatisch. Fürs Spielen reicht der eigene Spieler.

## 2. Daten sammeln

**a) Eigene Matches** (bauen die Tabelle „Einheit → Karte", die die Replays benennt):
```
adb shell su -c "/data/local/tmp/crmem2 com.supercell.clashroyale collect /sdcard/crbot_data/own_01.jsonl"
```
Läuft, bis du Strg+C drückst. 5–10 Matches/Trainings spielen — **mit verschiedenen
Karten**: jede Karte, die du selbst mal spielst, kann der Bot danach auch in Replays erkennen.

**b) Top-Ladder-Replays:** Im Replay sind **beide Hände und beide Elixire** lesbar
(`players` zeigt 2 Objekte, beide „Hand lesbar"; `collect` meldet „Replay-Modus").
Damit werden die Züge beider Top-Spieler direkt aus der Hand benannt, inkl. Zauber. CR → Top-Spieler-Profile / TV Royale → Replays abspielen,
dabei parallel sammeln (Dateiname wechseln):
```
adb shell su -c "/data/local/tmp/crmem2 com.supercell.clashroyale collect /sdcard/crbot_data/replay_01.jsonl"
```
Mehrere Replays hintereinander in eine Datei sind ok — Episoden werden automatisch getrennt.

**c) Auf den PC:**
```
adb pull /sdcard/crbot_data C:\crbot\data
```

## 3. Training (PC)

```
pip install numpy
cd C:\crbot\crtrain
python selftest.py                                   # muss mit "SELBSTTEST OK" enden
python build_dataset.py C:\crbot\data\*.jsonl -o dataset
python train_bc.py dataset -o model --epochs 40
```

**Die Ausgabe lesen:**
- `Benennung: Hand A, Speicher B, Signatur C, unbekannt D` — *Speicher* = Karte direkt aus
  dem Daten-Objekt der Einheit gelesen (passt zu den Elixir-Kosten). *unbekannt* = vor allem
  Zauber (keine Einheit) → Kosten-Klasse (`u4` = „irgendeine 4er").
- `Val: Spielen? …  Karte … (Top3 …)  Zelle …` — gegen die angezeigte Baseline vergleichen.
  Karte deutlich über `1 / Anzahl Klassen` = lernt was.

## 4. Bot laufen lassen

```
python play.py model --from-file C:\crbot\data\own_01.jsonl   # offline, ohne Handy
python play.py model                                           # live, aber nur ANZEIGEN
python play.py model --live                                    # tippt wirklich
```

**Vor `--live` kalibrieren** (oben in `play.py`, `CFG`):
1. Android Entwickleroptionen → **Zeigerposition** an.
2. Finger auf die 4 Kartenslots → Koordinaten in `card_slots_px`.
3. Linke/rechte Spielfeldkante + deine Grundlinie (`y_bot`) + gegnerische (`y_top`) → `arena_px`.
4. Prüfen, dass Slot 0 im Speicher = linke Karte auf dem Screen ist (im Dry-Run vergleichen).

## Ehrliche Grenzen (v1)

- **Player-Signatur** (Elixir beider Spieler) ist aus 2 Matches abgeleitet — in Replays
  unverifiziert. `players` prüfen. Ohne Elixir: Fallback auf Spawn-Schübe, Karten unbenannt.
- **Zauber** spawnen keine Einheit → ihr Ziel ist nicht lernbar; der Bot zielt per Heuristik
  auf die vorderste Gegner-Einheit.
- **Kinder-Einheiten** (Golem-Splitter, Hexen-Skelette, Grabstein) können als Teil eines Zugs
  mitgezählt werden.
- **Position** wird erst nach ~4 Ticks Bewegung gelernt; stehende Einheiten bleiben ohne.
- **Turm-Reihenfolge** (welche 3 Türme wem gehören) ist eine Annahme — konsistent, aber ungeprüft.
- **CR-Update** → `VTABLE_OFF`, `PL_OFF20`, `PL_OFFC0` und die Hand-Offsets in crmem.c neu prüfen.
- Imitation macht einen **Nachahmer**, keinen Top-Bot — das ist die Startbasis für RL (Phase 2).


## 5. Selbst-Lernen (v2): so wird er besser

**Kern:** `tracker.py` baut aus den collect-Daten Tick fuer Tick EINEN Spielzustand -- im
Training und live identisch: Tuerme (Besitzer, Spur, Koenig aktiv), Kronen, Laufrichtung,
jeder Zug mit Karte, Einheiten mit Karte/Wert/Fortschritt, Gegner-Elixier (gelesen oder
geschaetzt), Gegner-Deck + wahrscheinliche Gegner-Hand, eigene naechste Karte,
Elixier-Tempo (1x/2x/3x gemessen), verschwendetes Elixier.

**Bewertung (Elixier-Einheiten):** Bilanz Phi = Tuerme (Prinzessin 10, Koenig 20) +
Truppen-Wert x HP x (1 + 0.25 x Fortschritt) + Elixier/Tempo - verschwendetes Elixier
+/- 3 fuer aktiven Koenig; am Ende Sieg/Niederlage +-20 und +-4 je Krone.
Ziel eines Zugs = Bilanz-Aenderung 8 s + abgezinster Wert des Folgezustands (Kritiker),
halb gemischt mit der echten Rueckgabe bis zum Match-Ende.

**Lernen (train_bc.py):** Offline-RL (Advantage-Weighted Regression). Zuege, die besser
ausgingen als in der Lage ueblich, werden haeufiger. Eigene Matches zaehlen mehr als
Replays (Replays sinken auf 25 % Gewicht), neuere mehr als aeltere.

**Aktionen:** spielen? -> welcher Hand-Slot (Zeiger-Netz mit Karten-Einbettung, geht mit
jedem Deck) -> welche Zelle (9 x 16 ueber das ganze Feld; Truppen nur eigene Haelfte,
"Tasche" nach zerstoertem Turm, Zauber/Miner/Bohrer ueberall).

**Ausprobieren:** live entscheidet er zufaellig nach seinen Wahrscheinlichkeiten,
10 % der Platzierungen komplett zufaellig (`--explore`). Jede Entscheidung wird mit ins
Match-Log geschrieben ("act") -> exaktes Lernen auch fuer Zauber-Ziele. `--greedy` = ernst.

**Kontrolle:** `ergebnisse.csv` (Sieg/Niederlage je Modell-Stand). Gewinnt ein neues
Modell nach 10 Matches 20 Prozentpunkte schlechter als das vorige, wird es automatisch
zurueckgerollt. Slot-Reihenfolge und Links/Rechts werden live geprueft und korrigiert.

**Starten:** `spielen_und_lernen.bat` (trainiert, spielt, lernt alle 10 Matches).

## 6. Profi-Entscheidung (v3)
- knowledge.py: Kartenwissen (Luft/Boden, Gebaeude-Jaeger, Flaechenschaden, Schwarm, Zauber-Radien).
  Allgemeines Spielwissen, NICHT aus dem Build gemessen, grob in Stufen -- anpassbar an einer Stelle.
- Konter-Merkmale je Handkarte, Zauber-Wert, Bestrafungs-Fenster, Konter des Gegners im Zyklus.
- Zugbewerter (Q-Netz): bewertet einen konkreten Zug (Karte + Zelle). Live werden pro Entscheidung
  bis ~30 Kandidaten durchgerechnet. Sein Gewicht richtet sich nach seiner Pruefungs-Genauigkeit.
- tactics.py: Regeln (Wert-Zauber, Abwehr, Bestrafen, nicht lecken, zurueckhalten) + Suche.
  Regel-Gewicht sinkt mit eigener Erfahrung (min. 30 %), Netz-Gewicht steigt.
- Erkunden sinkt automatisch von 10 % auf 3 % (ueber 300 eigene Matches). --explore setzt es fest.
- Gegner-Karten kommen jetzt direkt aus dem Speicher ("cid" je Einheit), wenn seine Hand nicht lesbar ist.
- Goblin Barrel und Graveyard duerfen ueberall hin.

## 7. Simulator + Auto-Abstimmung (v3.1) -- laeuft alles von selbst mit
- kartenwerte.py misst bei jedem Nachtrainieren aus ALLEN Aufnahmen: HP, Lauftempo, Reichweite,
  Schaden/s je Karte + Turm-Schaden. Ungemessen bleibt leer (keine erfundenen Zahlen).
- sim.py rechnet die 8 besten Kandidaten 6 s voraus (nur mit gemessenen Karten).
  Im Training prueft er sich selbst (Simulator-Pruefung r). Live AN erst ab 30 simulierten
  Zuegen und r >= 0.10, Gewicht waechst mit r.
- tuning.py: Regel-Werte werden pro Match leicht gestreut, alle 30 Matches wandern sie Richtung
  besserer Ergebnisse. Stand in tuning.json (loeschen = Startwerte).
