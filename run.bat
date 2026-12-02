@echo off
setlocal
cd /d "%~dp0"
title Master Deck
if exist ".venv\Scripts\python.exe" goto run
echo Setting up Master Deck. This happens once and takes about a minute...
python -m venv .venv
if errorlevel 1 goto nopython
".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -q -r requirements.txt
if errorlevel 1 goto failed
:run
set MASTERDECK_OPEN=1
".venv\Scripts\python.exe" -m masterdeck.server
goto end
:nopython
echo Python 3.10 or newer is needed. Install it from python.org and run this again.
pause
goto end
:failed
echo The setup could not finish. Check the internet connection and run this again.
pause
:end
endlocal
