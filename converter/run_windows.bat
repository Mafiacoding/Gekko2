@echo off
setlocal
cd /d "%~dp0"
py -3.11 main.py
if errorlevel 1 (
  echo.
  echo Python 3.11+ with tkinter is required. Install it from python.org.
  pause
)
