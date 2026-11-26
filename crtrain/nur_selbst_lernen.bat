@echo off
rem NUR SELBSTSPIEL: der Bot lernt ausschliesslich aus seinen eigenen Matches.
rem  - beim ersten Start: ungelerntes Start-Modell (altes Replay-Modell wird nach modelle\ gesichert)
rem  - anfangs spielt er nach Profi-Regeln + Ausprobieren, alle 10 Matches lernt er dazu
rem  - Replays (C:\crbot\crbot_data) dienen nur als "Lineal" fuer Positionen und zum Messen der Kartenwerte
rem Vorher: Clash Royale offen, im Hauptmenue. Stoppen: Strg+C (lernt dann noch einmal).
cd /d "%~dp0"
if not exist modelle mkdir modelle
python play.py model --live --auto --record "C:\crbot\selbst" --retrain-every 10 --nur-selbst
pause
