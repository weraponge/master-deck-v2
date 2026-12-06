@echo off
setlocal
cd /d "%~dp0"
title Build Master Deck

where python >nul 2>nul
if errorlevel 1 (
  echo Python 3.10 or newer is required to build Master Deck.
  echo Install it from https://www.python.org/downloads/windows/ and enable "Add Python to PATH".
  exit /b 1
)

echo Installing build dependencies...
python -m pip install --upgrade pip
if errorlevel 1 exit /b 1
python -m pip install -r requirements.txt pyinstaller
if errorlevel 1 exit /b 1

echo Building dist\MasterDeck.exe...
python -m PyInstaller --clean --noconfirm masterdeck.spec
if errorlevel 1 exit /b 1

echo.
echo Built: %CD%\dist\MasterDeck.exe
echo Run that file to start the local console at http://localhost:8790
endlocal
