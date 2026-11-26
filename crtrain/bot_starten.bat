@echo off
rem Doppelklick oder im Terminal: bot_starten.bat
rem Bot spielt selbst (Trainingslager), nimmt jedes Match auf und trainiert alle 10 Matches neu.
rem Stoppen: Strg+C im Fenster.
cd /d "%~dp0"
python play.py model --live --auto --record "C:\crbot\selbst" --retrain-every 10
pause
