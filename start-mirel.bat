@echo off
chcp 65001 >nul
cd /d "%~dp0"
if exist "mirel_env.bat" call "mirel_env.bat"
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"

if exist "mirel_3d.exe" (
    call "Mirel.bat"
    exit /b %errorlevel%
)
if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" "mirel_3d.py"
    exit /b %errorlevel%
)
where python >nul 2>&1
if not errorlevel 1 (
    python "mirel_3d.py"
    exit /b %errorlevel%
)
echo ERROR: mirel_3d.exe and Python were not found! Run install_windows.bat or build_exe.bat.
pause
exit /b 1
