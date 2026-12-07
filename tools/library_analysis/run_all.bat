@echo off
setlocal
cd /d "%~dp0"
if "%~1"=="" (
  .venv\Scripts\python.exe gpu_dispatch.py --gpus 0
) else (
  .venv\Scripts\python.exe gpu_dispatch.py --gpus "%~1"
)
exit /b %errorlevel%
