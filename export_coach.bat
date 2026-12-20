@echo off
rem Refresh Garmin data and dashboard, then write coach_export.md (last 6 weeks). Double-click to run.
cd /d "%~dp0"
set "PY=%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
if not exist "%PY%" set "PY=python"

echo Pulling new Garmin data...
"%PY%" pull.py
if errorlevel 1 goto fail

echo.
echo Building dashboard...
"%PY%" build.py
if errorlevel 1 goto fail

echo.
echo Writing coach export...
"%PY%" export_coach.py
if errorlevel 1 goto fail

start "" notepad "%~dp0coach_export.md"
echo.
echo Done - coach_export.md is ready in %~dp0
ping -n 5 127.0.0.1 >nul
exit /b 0

:fail
echo.
echo Something went wrong - see the message above.
pause
exit /b 1
