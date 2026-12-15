@echo off
rem Midway helper launcher. Normal start uses pythonw: no console window at all,
rem so nothing pops up over the game. Output goes to logs\helper.log; quit from the floating panel.
rem Options whose results are printed (--check, --rebuild, --update-tujian, --update-stats, --no-float, --help) run in this window.
cd /d "%~dp0"
python -c "import sys" >nul 2>nul
if errorlevel 1 (
  echo Python not found. Please install Python 3.10+ from https://www.python.org/ and tick "Add to PATH".
  pause
  exit /b 1
)
set "MIDWAY_CONSOLE="
for %%a in (%*) do (
  if /i "%%~a"=="--check" set "MIDWAY_CONSOLE=1"
  if /i "%%~a"=="--rebuild" set "MIDWAY_CONSOLE=1"
  if /i "%%~a"=="--update-tujian" set "MIDWAY_CONSOLE=1"
  if /i "%%~a"=="--update-stats" set "MIDWAY_CONSOLE=1"
  if /i "%%~a"=="--no-float" set "MIDWAY_CONSOLE=1"
  if /i "%%~a"=="--help" set "MIDWAY_CONSOLE=1"
  if /i "%%~a"=="-h" set "MIDWAY_CONSOLE=1"
)
if defined MIDWAY_CONSOLE goto console
rem pythonw.exe of the same Python installation as python.exe
set "MIDWAY_PYW="
for /f "delims=" %%p in ('python -c "import os,sys;print(os.path.dirname(sys.executable))"') do set "MIDWAY_PYW=%%p\pythonw.exe"
if not defined MIDWAY_PYW goto console
if not exist "%MIDWAY_PYW%" goto console
start "" "%MIDWAY_PYW%" run.py %*
exit /b 0
:console
python run.py %*
if errorlevel 1 pause
