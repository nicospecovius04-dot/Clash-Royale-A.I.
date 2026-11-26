@echo off
rem Holt alle Aufnahmen vom Handy nach C:\crbot\crbot_data
"C:\platform-tools\adb.exe" pull /sdcard/crbot_data C:\crbot
echo.
dir /b C:\crbot\crbot_data\*.jsonl
pause
