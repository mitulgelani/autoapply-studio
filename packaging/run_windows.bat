@echo off
setlocal
cd /d "%~dp0.."
if not exist ".venv\Scripts\python.exe" (
  echo Please run packaging\install_windows.bat first.
  pause
  exit /b 1
)
".venv\Scripts\python.exe" -m packages.ui %*
if errorlevel 1 pause
