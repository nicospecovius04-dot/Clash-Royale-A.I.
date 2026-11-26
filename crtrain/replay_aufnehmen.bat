@echo off
rem Doppelklick, WAEHREND ein Replay laeuft. Stoppen mit Strg+C, wenn das Replay vorbei ist.
rem Jede Aufnahme bekommt automatisch einen eigenen Namen (Datum + Uhrzeit).
for /f %%i in ('powershell -NoProfile -Command "Get-Date -Format yyyyMMdd_HHmmss"') do set STAMP=%%i
set ADB=C:\platform-tools\adb.exe
echo Aufnahme -> /sdcard/crbot_data/replay_%STAMP%.jsonl
echo Warte auf "Haende lesbar=2/2" in der Statuszeile. Ende: Strg+C
"%ADB%" shell su -c "mkdir -p /sdcard/crbot_data"
"%ADB%" shell su -c "/data/local/tmp/crmem2 com.supercell.clashroyale collect /sdcard/crbot_data/replay_%STAMP%.jsonl"
pause
