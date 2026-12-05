@echo off
setlocal
cd /d "%~dp0"
py -3.11 -m PyInstaller --version >nul 2>&1
if errorlevel 1 (
  echo PyInstaller is required: py -3.11 -m pip install pyinstaller
  exit /b 1
)
py -3.11 -m PyInstaller --noconfirm --clean --onefile --windowed --name Gekko2WiiUConverter --paths "%CD%" main.py
if errorlevel 1 exit /b 1
echo.
echo Built: %CD%\dist\Gekko2WiiUConverter.exe
echo The EXE still needs this Gekko2 source tree, pinned PS2Recomp tools and devkitPro/wut.
