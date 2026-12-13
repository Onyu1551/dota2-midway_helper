@echo off
cd /d "%~dp0"
where python >nul 2>nul
if errorlevel 1 (
  echo Python not found. Please install Python 3.10+ from https://www.python.org/ and tick "Add to PATH".
  pause
  exit /b 1
)
python run.py --minimize-console %*
if errorlevel 1 pause
