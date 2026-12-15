@echo off
cd /d "%~dp0"
set ZHUPI_FORCE_MOCK=1
set GRADIO_ANALYTICS_ENABLED=False
if not exist .venv\Scripts\python.exe python -m venv .venv
if errorlevel 1 goto failed
if not exist .venv\installed (
 .venv\Scripts\python.exe -m pip install -r requirements.txt
 if errorlevel 1 goto failed
 echo ok>.venv\installed
)
echo http://127.0.0.1:7860
.venv\Scripts\python.exe app.py
:failed
pause
