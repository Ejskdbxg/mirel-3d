@echo off
cd /d "%~dp0"
echo ==========================================
echo   Mirel 3D - All-in-One Windows Installer
echo ==========================================
echo.

REM 1. Check / install Python 3.12
where python >nul 2>&1
if errorlevel 1 (
    echo [1/5] Python not found. Installing Python 3.12 via winget...
    winget install -e --id Python.Python.3.12 --accept-package-agreements --accept-source-agreements
    if exist "%LOCALAPPDATA%\Programs\Python\Python312\python.exe" (
        set "PATH=%LOCALAPPDATA%\Programs\Python\Python312;%LOCALAPPDATA%\Programs\Python\Python312\Scripts;%PATH%"
    ) else (
        echo Please close this window and run install_windows.bat again after Python finishes installing.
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
echo [4/5] Installing Python packages (this may take 1-2 minutes)...
if not exist ".venv\Scripts\python.exe" (
    python -m venv .venv
)
.venv\Scripts\python.exe -m pip install --upgrade pip
.venv\Scripts\python.exe -m pip install numpy requests edge-tts faster-whisper piper-tts sounddevice pillow pycaw comtypes pyautogui PyQt6 PyQt6-WebEngine torch

REM 5. Download local AI models (qwen2.5:7b + vision qwen2.5vl:3b)
echo [5/5] Downloading local AI brain + vision (qwen2.5:7b + qwen2.5vl:3b)...
where ollama >nul 2>&1
if not errorlevel 1 (
    start "" /B ollama serve >nul 2>&1
    timeout /t 3 /nobreak >nul
    ollama pull qwen2.5:7b
    ollama pull qwen2.5vl:3b
) else (
    echo NOTE: Restart PC or open a new terminal and run: ollama pull qwen2.5:7b ^&^& ollama pull qwen2.5vl:3b
)

echo.
echo === Done! Launching Mirel 3D... ===
.venv\Scripts\python.exe mirel_3d.py
pause
