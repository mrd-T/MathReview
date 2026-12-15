@echo off
setlocal
set "URL=http://127.0.0.1:7862"
curl.exe --noproxy "*" -fsS --max-time 3 "%URL%/config" 2>nul | findstr /C:"MathReview" >nul
if not errorlevel 1 (
  start "" "%URL%"
  exit /b 0
)
echo Open %URL% when ready. Press Ctrl+C to stop.
wsl.exe -d Ubuntu-22.04 -u dev --cd /home/dev/projects/MathReview -- ./run-wsl.sh demo
if errorlevel 1 pause
