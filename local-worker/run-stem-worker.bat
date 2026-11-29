@echo off
setlocal
cd /d "%~dp0"
where py >nul 2>nul || (echo Install Python 3.10 x64 and enable Add Python to PATH. & pause & exit /b 1)
py -3.10 --version >nul 2>nul || (echo Python 3.10 is required. & pause & exit /b 1)
if not exist .venv py -3.10 -m venv .venv
if errorlevel 1 goto failed
call .venv\Scripts\activate.bat
python -m pip install --upgrade pip
if errorlevel 1 goto failed
python -m pip install -r requirements-local-worker.txt
if errorlevel 1 goto failed
python stem_worker.py
if errorlevel 1 goto failed
pause
exit /b 0
:failed
echo Setup or separation failed. Read README.md.
pause
exit /b 1
