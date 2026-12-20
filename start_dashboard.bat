@echo off
rem Starts the dashboard server silently in the background (if it isn't running yet)
rem and opens http://localhost:8765 in your browser.
cd /d "%~dp0"
set "PYW=%LOCALAPPDATA%\Programs\Python\Python312\pythonw.exe"
if not exist "%PYW%" set "PYW=pythonw"
start "" "%PYW%" serve.py
