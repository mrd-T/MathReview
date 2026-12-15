@echo off
setlocal
set "URL=http://127.0.0.1:7862"
powershell.exe -NoProfile -Command "if (curl.exe --noproxy '*' -fsS --max-time 4 http://127.0.0.1:7862/config | Select-String -SimpleMatch 'MathReview' -Quiet) {exit 0}; exit 1" 2>nul
if not errorlevel 1 (
  start "" "%URL%"
  exit /b 0
)
echo Open %URL% when ready. Press Ctrl+C to stop.
wsl.exe -d Ubuntu-22.04 -u dev --cd /home/dev/projects/MathReview -- ./run-wsl.sh demo
if errorlevel 1 pause
