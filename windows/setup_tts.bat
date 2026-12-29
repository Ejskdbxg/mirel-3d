@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0.."

set "ROOT_DIR=%CD%"
set "VENV_PY=%ROOT_DIR%\.venv\Scripts\python.exe"
set "REQ_FILE=%ROOT_DIR%\windows\requirements-tts-win.txt"

if exist "%ROOT_DIR%\mirel_env.bat" call "%ROOT_DIR%\mirel_env.bat"
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"

echo ==================================================
echo   Mirel 3D - Windows TTS Setup (.venv)
echo ==================================================
echo Root: %ROOT_DIR%
echo.

if not exist "%VENV_PY%" (
    echo [1/4] Creating .venv at %ROOT_DIR%\.venv ...
    where python >nul 2>&1
    if errorlevel 1 (
        echo ERROR: Python not found in PATH! Install Python 3.12 first.
        exit /b 1
    )
    python -m venv "%ROOT_DIR%\.venv"
    if errorlevel 1 (
        echo ERROR: Failed to create %ROOT_DIR%\.venv
        exit /b 1
    )
) else (
    echo [1/4] Found venv: %VENV_PY%
)

echo [2/4] Installing Windows TTS dependencies into .venv...
"%VENV_PY%" -m pip install --upgrade pip
"%VENV_PY%" -m pip install -r "%REQ_FILE%"
if errorlevel 1 (
    echo ERROR: Failed to install one or more TTS packages from %REQ_FILE%
    exit /b 1
)

echo.
echo [3/4] Checking voice model files in %ROOT_DIR%\voices\ ...
if exist "%ROOT_DIR%\voices\v4_ru.pt" (
    echo   [OK] Silero v4_ru.pt found
) else (
    echo   [WARN] Missing voices\v4_ru.pt (Silero offline TTS will not work)
)
if exist "%ROOT_DIR%\voices\ru_RU-irina-medium.onnx" (
    echo   [OK] Piper ru_RU-irina-medium.onnx found
) else (
    echo   [INFO] Piper model not found (optional)
)

echo.
echo [4/4] Running TTS Doctor check...
"%VENV_PY%" "%ROOT_DIR%\windows\tts_doctor.py"
set "DOC_RC=%errorlevel%"
if not "%DOC_RC%"=="0" (
    echo.
    echo [FAIL] TTS Doctor exited with code %DOC_RC%. See output above and mirel.log.
    exit /b %DOC_RC%
)

echo.
echo [OK] Windows TTS setup and audio playback check passed!
exit /b 0
