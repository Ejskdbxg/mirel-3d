@echo off
cd /d "%~dp0"
if exist "mirel_env.bat" call "mirel_env.bat"
if not exist ".venv\Scripts\python.exe" (
    echo ERROR: Run install_windows.bat or install_windows_choose_drive.bat first!
    pause
    exit /b 1
)
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
.venv\Scripts\python.exe mirel_3d.py
