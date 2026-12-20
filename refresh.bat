@echo off
rem Pull new Garmin data, rebuild the dashboard, open it. Double-click to run.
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

rem open the dashboard (with working buttons) in Chrome
call "%~dp0start_dashboard.bat"
echo.
echo Done - the dashboard is open in your browser.
ping -n 5 127.0.0.1 >nul
exit /b 0

:fail
echo.
echo Something went wrong - see the message above.
pause
exit /b 1
