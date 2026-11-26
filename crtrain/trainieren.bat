@echo off
rem Doppelklick oder im Terminal: trainieren.bat
rem 1) sichert das alte Modell nach modelle\  2) baut den Datensatz  3) trainiert  4) sichert das neue Modell
cd /d "%~dp0"
for /f %%i in ('powershell -NoProfile -Command "Get-Date -Format yyyyMMdd_HHmmss"') do set STAMP=%%i
if not exist modelle mkdir modelle

if exist model.npz (
    echo === alten Stand sichern: modelle\model_vor_%STAMP% ===
    copy /y model.npz "modelle\model_vor_%STAMP%.npz" >nul
    if exist model_meta.json copy /y model_meta.json "modelle\model_vor_%STAMP%_meta.json" >nul
)

echo === Datensatz bauen ===
echo --- Kartenwerte messen (fuer den Simulator) ---
python kartenwerte.py "C:\crbot\crbot_data\*.jsonl" "C:\crbot\selbst\*.jsonl" -o kartenwerte.json
python build_dataset.py "C:\crbot\crbot_data\*.jsonl" "C:\crbot\selbst\*.jsonl" -o dataset
if errorlevel 1 goto fehler
echo.
echo === Training ===
python train_bc.py dataset -o model --epochs 40
if errorlevel 1 goto fehler

echo.
echo === neuen Stand sichern: modelle\model_%STAMP% ===
copy /y model.npz "modelle\model_%STAMP%.npz" >nul
copy /y model_meta.json "modelle\model_%STAMP%_meta.json" >nul
echo.
echo Fertig: model.npz (+ Kopien in modelle\)
pause
exit /b 0
:fehler
echo.
echo FEHLER - siehe Meldung oben
pause
exit /b 1
