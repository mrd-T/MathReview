@echo off
setlocal
set "URL=http://127.0.0.1:7862"
powershell.exe -NoProfile -Command "try { if ((Invoke-RestMethod -Uri 'http://127.0.0.1:7862/config' -TimeoutSec 4).title -like 'MathReview*') { exit 0 } } catch {} exit 1"
if not errorlevel 1 (
  start "" "%URL%"
  exit /b 0
)
echo Open %URL% when ready. Press Ctrl+C to stop.
wsl.exe -d Ubuntu-22.04 -u dev --cd /home/dev/projects/MathReview -- ./run-wsl.sh demo
if errorlevel 1 pause
