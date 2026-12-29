@echo off
chcp 65001 >nul
cd /d "%~dp0"
if exist "mirel_env.bat" call "mirel_env.bat"
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"

echo ==================================================
echo   Mirel 3D - Voice Diagnostics (Primary + SAPI)
echo ==================================================
echo.

if exist "mirel_3d.exe" (
    "mirel_3d.exe" --test-voice
    pause
    exit /b %errorlevel%
)

set "PY_EXE="
if exist ".venv\Scripts\python.exe" set "PY_EXE=.venv\Scripts\python.exe"
if not defined PY_EXE (
    where python >nul 2>&1 && set "PY_EXE=python"
)
if not defined PY_EXE (
    echo ERROR: Neither mirel_3d.exe nor Python was found!
    pause
    exit /b 1
)

if exist "windows\tts_doctor.py" (
    "%PY_EXE%" "windows\tts_doctor.py" %*
    if errorlevel 1 (
        pause
        exit /b %errorlevel%
    )
)
"%PY_EXE%" -c "import voice; voice.check_tts_models(verbose=True); print('[1/2] Testing primary TTS...'); voice.speak('\u041f\u0440\u0438\u0432\u0435\u0442, \u044f \u041c\u0438\u0440\u0435\u043b\u044c! \u041f\u0440\u043e\u0432\u0435\u0440\u043a\u0430 \u043e\u0441\u043d\u043e\u0432\u043d\u043e\u0433\u043e \u0433\u043e\u043b\u043e\u0441\u0430.', blocking=True); print('[2/2] Testing Windows SAPI fallback...'); ok = voice._win_sapi_speak('\u041f\u0440\u043e\u0432\u0435\u0440\u043a\u0430 \u0437\u0430\u043f\u0430\u0441\u043d\u043e\u0433\u043e \u0433\u043e\u043b\u043e\u0441\u0430 \u0412\u0438\u043d\u0434\u043e\u0443\u0441.'); print('SAPI result:', ok)"
pause
