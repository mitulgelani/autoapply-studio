@echo off
rem Optional: build the one-folder app on this computer, with the same recipe as CI. The
rem result is not code-signed, so Windows SmartScreen may warn on another computer.
setlocal
cd /d "%~dp0.."
if not exist ".venv\Scripts\python.exe" (
  echo Please run packaging\install_windows.bat first.
  pause
  exit /b 1
)
".venv\Scripts\python.exe" -m pip install --disable-pip-version-check "pyinstaller>=6.0"
if errorlevel 1 goto failed
".venv\Scripts\python.exe" -m PyInstaller --noconfirm --clean packaging\AutoApplyStudio.spec
if errorlevel 1 goto failed
echo.
echo Built dist\AutoApplyStudio\AutoApplyStudio.exe
echo Keep the whole folder together: the .exe does not work on its own.
echo To make an installer from it, see "Build a Windows installer" in README.md.
pause
exit /b 0

:failed
echo The build did not finish. The message above says why.
pause
exit /b 1
