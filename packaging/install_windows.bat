@echo off
setlocal
cd /d "%~dp0.."
echo AutoApply Studio - setup
echo.

set "PY="
py -3 -c "import sys; sys.exit(sys.version_info < (3, 11))" >nul 2>nul
if not errorlevel 1 set "PY=py -3"
if defined PY goto found
python -c "import sys; sys.exit(sys.version_info < (3, 11))" >nul 2>nul
if not errorlevel 1 set "PY=python"
if defined PY goto found
echo Python 3.11 or newer was not found.
echo Get it from https://www.python.org/downloads/ and tick "Add python.exe to PATH".
echo Then run this file again.
goto failed

:found
echo [1/3] Creating the private Python environment in .venv
if not exist ".venv\Scripts\python.exe" %PY% -m venv .venv
if not exist ".venv\Scripts\python.exe" goto failed

echo [2/3] Installing the app's libraries. This can take a few minutes.
".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -r packaging\requirements-windows.txt
if errorlevel 1 goto failed

echo [3/3] Installing the browser used when Microsoft Edge is not available
".venv\Scripts\python.exe" -m playwright install chromium
if errorlevel 1 goto failed

echo.
echo Done. Next steps:
echo   1. Double-click packaging\run_windows.bat
echo   2. Import your resume, then follow the screens from top to bottom.
echo Your data is stored in %LOCALAPPDATA%\AutoApplyStudio
echo.
pause
exit /b 0

:failed
echo.
echo Setup did not finish. The message above says why.
pause
exit /b 1
