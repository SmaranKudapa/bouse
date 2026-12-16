@echo off
rem Double-click this to start bouse. The first run sets everything up.
cd /d "%~dp0"
chcp 65001 >nul
set PYTHONIOENCODING=utf-8

if not exist ".venv\Scripts\python.exe" (
  echo Setting up bouse for the first time...
  python -m venv .venv || (
    echo.
    echo Couldn't find Python. Install it from python.org and tick "Add python.exe to PATH".
    pause
    exit /b 1
  )
)
rem Quick when everything is already installed; picks up new requirements after a git pull.
".venv\Scripts\python.exe" -m pip install -q --disable-pip-version-check -r requirements.txt

".venv\Scripts\python.exe" server.py %*
pause
