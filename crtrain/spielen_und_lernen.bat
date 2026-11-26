@echo off
rem EIN Doppelklick fuer alles:
rem   1) altes Modell sichern  2) aus Replays trainieren  3) Bot spielt im Trainingslager
rem   4) jedes Match wird aufgenommen, alle 10 Matches lernt er daraus neu (mit Bewertung)
rem Vorher: Clash Royale offen, im Hauptmenue. Stoppen: Strg+C.
cd /d "%~dp0"
for /f %%i in ('powershell -NoProfile -Command "Get-Date -Format yyyyMMdd_HHmmss"') do set STAMP=%%i
if not exist modelle mkdir modelle
if exist model.npz (
    echo === alten Stand sichern: modelle\model_vor_%STAMP% ===
    copy /y model.npz "modelle\model_vor_%STAMP%.npz" >nul
    if exist model_meta.json copy /y model_meta.json "modelle\model_vor_%STAMP%_meta.json" >nul
)

echo === 1/3 Datensatz aus Replays + eigenen Matches ===
echo --- Kartenwerte messen (fuer den Simulator) ---
python kartenwerte.py "C:\crbot\crbot_data\*.jsonl" "C:\crbot\selbst\*.jsonl" -o kartenwerte.json
python build_dataset.py "C:\crbot\crbot_data\*.jsonl" "C:\crbot\selbst\*.jsonl" -o dataset
if errorlevel 1 goto fehler

echo === 2/3 Training ===
python train_bc.py dataset -o model --epochs 40
if errorlevel 1 goto fehler
copy /y model.npz "modelle\model_%STAMP%.npz" >nul
copy /y model_meta.json "modelle\model_%STAMP%_meta.json" >nul

echo === 3/3 Bot spielt und lernt (alle 10 Matches neu trainieren) ===
python play.py model --live --auto --record "C:\crbot\selbst" --retrain-every 10
pause
exit /b 0
:fehler
echo.
echo FEHLER - siehe Meldung oben
pause
exit /b 1
