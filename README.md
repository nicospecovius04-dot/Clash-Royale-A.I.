# crbot – selbstlernender Clash-Royale-Bot (Android, extern)

Ein Bot für **Clash Royale** (`com.supercell.clashroyale`), der auf einem gerooteten Android-Gerät
den Spielzustand **extern aus dem Speicher liest** und per `adb` Karten setzt. Er lernt aus
Top-Ladder-Replays und vor allem aus seinen **eigenen Matches** (Offline-Reinforcement-Learning)
und spielt vollautomatisch im Trainingslager: Match starten, spielen, Ende wegklicken, aufnehmen,
alle 10 Matches nachtrainieren.

> Status: experimentell. Getestet auf Samsung Galaxy S7 (arm64, Magisk-Root) mit einem festen
> Spiel-Build. Speicher-Offsets sind build-abhängig.

## Aufbau

```
crmem.c            Speicher-Leser (C, arm64, process_vm_readv – keine Injektion, kein ptrace)
crtrain/
  tracker.py       Spielzustand Tick für Tick: Türme, Einheiten, Elixier, Hände, Kartenzyklus
  features.py      Merkmale für Netz und Zugbewerter
  knowledge.py     Kartenwissen (Luft/Boden, Gebäude-Jäger, Flächenschaden, Zauber-Radien, Konter)
  model.py         Netz in reinem numpy: Spielen?/Slot/Zelle + Kritiker + Zugbewerter (Q)
  tactics.py       Entscheidung live: Netz + Zugbewerter + weiche Profi-Regeln + Kandidaten-Suche
  sim.py           Vereinfachter Kampfsimulator (nur mit gemessenen Kartenwerten, prüft sich selbst)
  kartenwerte.py   Misst HP, Tempo, Reichweite, Schaden je Karte aus den Aufnahmen
  tuning.py        Auto-Abstimmung der Regel-Parameter über Match-Ergebnisse
  build_dataset.py Aufnahmen -> Lern-Datensatz (Bewertung: 8-s-Bilanz + Kritiker + Match-Ergebnis)
  train_bc.py      Training (Nachahmen + Advantage-Weighted Regression)
  play.py          Bot live: crmem-Stream, Erkennung, Entscheidungen, Taps, Aufnahme, Nachtrainieren
  calibrate.py     Kalibrierung (Spielfeld, Kartenslots, Menü-Buttons per Screenshot)
  buttons.py       Menü-Buttons per Template-Matching (OpenCV)
  selftest.py      Komplette Pipeline mit simulierten Matches
  *.bat            Windows-Startskripte
```

## Voraussetzungen

- Gerootetes Android-Gerät (arm64), USB-Debugging oder adb über WLAN
- Windows-PC mit Python 3, numpy, optional opencv-python
- Android NDK (clang) zum Bauen von `crmem`
- `adb` (platform-tools)

## Schnellstart

```
C:\android-ndk\toolchains\llvm\prebuilt\windows-x86_64\bin\clang.exe --target=aarch64-linux-android24 -O2 -o C:\crbot\crmem C:\crbot\crmem.c
```
```
adb push C:\crbot\crmem /data/local/tmp/crmem2
```
```
adb shell su -c "chmod 755 /data/local/tmp/crmem2"
```
```
cd /d C:\crbot\crtrain
```
```
python selftest.py
```
```
python calibrate.py match
```
```
python calibrate.py button kaempfen
```
```
python calibrate.py button ok
```
Dann starten:

- `spielen_und_lernen.bat` – lernt aus Replays + eigenen Matches
- `nur_selbst_lernen.bat` – lernt ausschließlich aus eigenen Matches

## Wie er lernt

- **Bewertung je Zug:** Bilanz-Änderung der nächsten 8 s (Türme, Einheiten-Wert, Elixier, Leck,
  König aktiv) + geschätzter Wert danach (Kritiker) + echtes Match-Ergebnis.
- **Training:** Advantage-Weighted Regression – Züge, die besser ausgingen als in der Lage üblich,
  werden häufiger. Kritiker und Zugbewerter lernen mit.
- **Selbstspiel:** Erkunden (10 % → 3 %), alle 10 Matches nachtrainieren, automatisches Zurückrollen,
  wenn ein neues Modell deutlich schlechter gewinnt.
- **Profi-Regeln** (Abwehr, Wert-Zauber, Elixier sparen, …) sind weich und verblassen mit
  wachsender Erfahrung bis auf 0 – am Ende entscheidet das gelernte Netz.

## Konfiguration

- `crtrain/calib.json` – Spielfeld und Kartenslots (gerätespezifisch, wird gesichert nach `C:\crbot\calib.json`)
- `crtrain/eigene_tuerme.json` – Max-HP deiner Türme (Turm-Level) für eindeutige Turm-Zuordnung
- `crtrain/tuning.json` – Stand der Auto-Abstimmung (löschen = Startwerte)

## Daten

Aufnahmen (`crbot_data/`, `selbst/`), Modelle und Kalibrierung werden **nicht** eingecheckt
(siehe `.gitignore`).
