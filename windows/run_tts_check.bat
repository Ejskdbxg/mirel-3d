@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0.."

set "ROOT_DIR=%CD%"
set "VENV_PY=%ROOT_DIR%\.venv\Scripts\python.exe"

if exist "%ROOT_DIR%\mirel_env.bat" call "%ROOT_DIR%\mirel_env.bat"
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"

echo ==================================================
echo   Mirel 3D - Windows TTS Check (Doctor)
echo ==================================================
echo.

if exist "%VENV_PY%" (
    "%VENV_PY%" "%ROOT_DIR%\windows\tts_doctor.py" %*
    set "RC=%errorlevel%"
) else (
    where python >nul 2>&1
    if errorlevel 1 (
        echo ERROR: Neither .venv\Scripts\python.exe nor python found!
        pause
        exit /b 1
    )
    python "%ROOT_DIR%\windows\tts_doctor.py" %*
    set "RC=%errorlevel%"
)

echo.
echo Exit code: %RC%
pause
exit /b %RC%
