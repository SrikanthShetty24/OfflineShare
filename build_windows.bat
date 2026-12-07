@echo off
rem Builds OfflineShare.exe: one file, no Python needed on the computers that run it.
rem Run this ONCE on a Windows PC that has Python and internet (internet is only needed to fetch PyInstaller).
cd /d "%~dp0"
where python >nul 2>&1
if not %errorlevel%==0 (
    echo Python was not found. Install it from https://www.python.org/downloads/ ^(tick "Add Python to PATH"^).
    pause
    exit /b 1
)
python -m pip install --upgrade pyinstaller
if not %errorlevel%==0 (
    echo Could not install PyInstaller. Check your internet connection and try again.
    pause
    exit /b 1
)
python -m PyInstaller --noconfirm --clean --onefile --noconsole --name OfflineShare --add-data "index.html;." launch.py
if not %errorlevel%==0 (
    echo Build failed. See the messages above.
    pause
    exit /b 1
)
rem --- optional: sign the .exe. Set SIGN_CMD to your signtool command, e.g.
rem   set SIGN_CMD=signtool sign /fd SHA256 /tr http://timestamp.digicert.com /td SHA256 /a
if defined SIGN_CMD (
    %SIGN_CMD% "dist\OfflineShare.exe"
    if not %errorlevel%==0 echo WARNING: signing failed; the .exe is unsigned.
)
rem --- optional: make a proper installer if Inno Setup 6 is installed
set ISCC=%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe
if exist "%ISCC%" (
    "%ISCC%" installer.iss
    if defined SIGN_CMD %SIGN_CMD% "installer\OfflineShare-Setup.exe"
) else (
    echo Inno Setup not found: skipping the installer. Get it from https://jrsoftware.org/isinfo.php to also build installer\OfflineShare-Setup.exe
)
echo.
echo Done. Your app is: %~dp0dist\OfflineShare.exe
echo Copy that single file to any Windows PC and double-click it. No Python is needed there.
pause
