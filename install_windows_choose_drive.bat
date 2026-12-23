@echo off
setlocal enabledelayedexpansion
cd /d "%~dp0"

echo ==================================================
echo   Mirel 3D - Windows Installer (Choose Drive)
echo ==================================================
echo.
echo Available drives (free space):
powershell -NoProfile -Command "Get-PSDrive -PSProvider FileSystem | Where-Object { $_.Free -gt 0 } | ForEach-Object { '{0}:  {1:N1} GB free' -f $_.Name, ($_.Free/1GB) }"
echo.

set "DRIVE="
set /p "DRIVE=Enter drive letter to install Mirel and AI models (example: D): "
set "DRIVE=%DRIVE::=%"
set "DRIVE=%DRIVE:\=%"
set "DRIVE=%DRIVE: =%"

if "%DRIVE%"=="" (
    echo ERROR: No drive letter entered.
    pause
    exit /b 1
)

if not exist "%DRIVE%:\" (
    echo ERROR: Drive %DRIVE%:\ does not exist!
    pause
    exit /b 1
)

set "TARGET_DIR=%DRIVE%:\Mirel-3D"
set "OLLAMA_DIR=%TARGET_DIR%\ollama_models"
set "HF_DIR=%TARGET_DIR%\hf_cache"
set "PIP_DIR=%TARGET_DIR%\pip_cache"

echo.
echo Everything will be stored on: %TARGET_DIR%
echo   - Ollama models (qwen2.5:7b ~4.7 GB): %OLLAMA_DIR%
echo   - Whisper cache (~460 MB):            %HF_DIR%
echo   - Pip cache:                          %PIP_DIR%
echo.

if not exist "%TARGET_DIR%" mkdir "%TARGET_DIR%"
if not exist "%OLLAMA_DIR%" mkdir "%OLLAMA_DIR%"
if not exist "%HF_DIR%" mkdir "%HF_DIR%"
if not exist "%PIP_DIR%" mkdir "%PIP_DIR%"

REM Copy project files to the chosen drive if running from a different folder
if /I not "%~dp0"=="%TARGET_DIR%\" (
    echo [0/5] Copying Mirel files to %TARGET_DIR%...
    xcopy /E /I /Y /Q "%~dp0*" "%TARGET_DIR%\" >nul
)

cd /d "%TARGET_DIR%"

REM Save env vars permanently for the current Windows user AND current session
setx OLLAMA_MODELS "%OLLAMA_DIR%" >nul
setx HF_HOME "%HF_DIR%" >nul
setx PIP_CACHE_DIR "%PIP_DIR%" >nul
set "OLLAMA_MODELS=%OLLAMA_DIR%"
set "HF_HOME=%HF_DIR%"
set "PIP_CACHE_DIR=%PIP_DIR%"

REM Save mirel_env.bat so start-mirel.bat always uses the chosen drive
(
    echo set "OLLAMA_MODELS=%OLLAMA_DIR%"
    echo set "HF_HOME=%HF_DIR%"
    echo set "PIP_CACHE_DIR=%PIP_DIR%"
) > "%TARGET_DIR%\mirel_env.bat"

REM 1. Check / install Python 3.12
where python >nul 2>&1
if errorlevel 1 (
    echo [1/5] Python not found. Installing Python 3.12 via winget...
    winget install -e --id Python.Python.3.12 --accept-package-agreements --accept-source-agreements
    if exist "%LOCALAPPDATA%\Programs\Python\Python312\python.exe" (
        set "PATH=%LOCALAPPDATA%\Programs\Python\Python312;%LOCALAPPDATA%\Programs\Python\Python312\Scripts;%PATH%"
    ) else (
        echo Please close this window and run install_windows_choose_drive.bat again after Python finishes installing.
        pause
        exit /b 1
    )
) else (
    echo [1/5] Python found!
)

REM 2. Check / install Ollama
where ollama >nul 2>&1
if errorlevel 1 (
    echo [2/5] Ollama not found. Installing Ollama via winget...
    winget install -e --id Ollama.Ollama --accept-package-agreements --accept-source-agreements
    if exist "%LOCALAPPDATA%\Programs\Ollama\ollama.exe" (
        set "PATH=%LOCALAPPDATA%\Programs\Ollama;%PATH%"
    )
) else (
    echo [2/5] Ollama found!
)

REM 3. Create config.json and memory.json from templates
echo [3/5] Preparing config and memory files...
if not exist config.json if exist config.example.json copy config.example.json config.json >nul
if not exist memory.json if exist memory.example.json copy memory.example.json memory.json >nul

REM 4. Create venv and install Python libraries
echo [4/5] Installing Python packages on %DRIVE%: (this may take 1-2 minutes)...
if not exist ".venv\Scripts\python.exe" (
    python -m venv .venv
)
.venv\Scripts\python.exe -m pip install --upgrade pip
.venv\Scripts\python.exe -m pip install requests edge-tts faster-whisper piper-tts sounddevice pillow pycaw comtypes

REM 5. Download local AI model qwen2.5:7b directly into %OLLAMA_DIR%
echo [5/5] Downloading local AI brain (qwen2.5:7b ~4.7 GB) to %OLLAMA_DIR%...
where ollama >nul 2>&1
if not errorlevel 1 (
    taskkill /IM ollama.exe /F >nul 2>&1
    timeout /t 1 /nobreak >nul
    start "" /B ollama serve >nul 2>&1
    timeout /t 3 /nobreak >nul
    ollama pull qwen2.5:7b
) else (
    echo NOTE: Restart PC or open a new terminal and run: ollama pull qwen2.5:7b
)

echo.
echo === Done! Mirel 3D installed on %TARGET_DIR% ===
echo Next time run: %TARGET_DIR%\start-mirel.bat
echo Launching Mirel 3D...
.venv\Scripts\python.exe mirel_3d.py
pause
