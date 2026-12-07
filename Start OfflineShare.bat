@echo off
rem Double-click to start Offline Share without a terminal window (needs Python installed).
cd /d "%~dp0"
where pythonw >nul 2>&1
if %errorlevel%==0 (
    start "" pythonw OfflineShare.pyw
    exit /b
)
where py >nul 2>&1
if %errorlevel%==0 (
    start "" py -3w OfflineShare.pyw
    exit /b
)
echo Python was not found. Install it from https://www.python.org/downloads/
echo and tick "Add Python to PATH" in the installer, then double-click this file again.
pause
