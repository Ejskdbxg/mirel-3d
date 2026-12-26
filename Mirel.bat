@echo off
title Mirel 3D
chcp 65001 >nul
cd /d "%~dp0"

if exist "mirel_env.bat" call "mirel_env.bat"
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"

REM Keep all caches (Whisper, Torch/Silero, Ollama, Temp) in this folder (e.g. D:\Mirel-3D\) instead of C:\
if not defined HF_HOME set "HF_HOME=%~dp0hf_cache"
if not defined TORCH_HOME set "TORCH_HOME=%~dp0torch_cache"
if not defined OLLAMA_MODELS set "OLLAMA_MODELS=%~dp0ollama_models"
set "TMP=%~dp0tmp"
set "TEMP=%~dp0tmp"
if not exist "%HF_HOME%" mkdir "%HF_HOME%" >nul 2>&1
if not exist "%TORCH_HOME%" mkdir "%TORCH_HOME%" >nul 2>&1
if not exist "%OLLAMA_MODELS%" mkdir "%OLLAMA_MODELS%" >nul 2>&1
if not exist "%TEMP%" mkdir "%TEMP%" >nul 2>&1

if not exist ".mirel_initialized" (
    echo [Mirel] First launch setup...
    if not exist "config.json" if exist "config.example.json" copy /Y "config.example.json" "config.json" >nul
    if not exist "memory.json" if exist "memory.example.json" copy /Y "memory.example.json" "memory.json" >nul
    if not exist "assets\models" mkdir "assets\models"
    echo initialized > ".mirel_initialized"
)

echo [Mirel] Checking Ollama at http://127.0.0.1:11434 ...
powershell -NoProfile -Command "try { $r = Invoke-WebRequest -UseBasicParsing -Uri 'http://127.0.0.1:11434/api/tags' -TimeoutSec 2; exit 0 } catch { exit 1 }"
if errorlevel 1 (
    where ollama >nul 2>&1
    if not errorlevel 1 (
        echo [Mirel] Starting Ollama server (models: %OLLAMA_MODELS%)...
        start "" /B ollama serve >nul 2>&1
        timeout /t 2 /nobreak >nul
    ) else (
        echo [Mirel] Ollama not found locally - will use API fallback if configured.
    )
)

echo [Mirel] Launching mirel_3d (logs: mirel.log)...
if exist "mirel_3d.exe" (
    start "" "mirel_3d.exe"
) else if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" "mirel_3d.py" >> "mirel.log" 2>&1
) else (
    echo ERROR: Neither mirel_3d.exe nor .venv\Scripts\python.exe was found!
    pause
    exit /b 1
)
