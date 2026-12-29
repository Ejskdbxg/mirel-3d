@echo off
title Mirel 3D - Windows Installer (Choose Drive)
cd /d "%~dp0"

echo ==================================================
echo   Mirel 3D - Windows Installer (Choose Drive)
echo ==================================================
echo.

if not exist "%~dp0mirel_3d.py" (
    echo ERROR: mirel_3d.py was not found next to this script!
    echo Please EXTRACT the entire ZIP archive to a folder first,
    echo and do not run the .bat file directly from inside the ZIP.
    echo.
    pause
    exit /b 1
)

echo Available drives (free space):
powershell -NoProfile -Command "Get-PSDrive -PSProvider FileSystem | Where-Object { $_.Free -gt 0 } | ForEach-Object { '{0}:  {1:N1} GB free' -f $_.Name, ($_.Free/1GB) }"
echo.

:ASK_DRIVE
set "DRIVE="
set /p "DRIVE=Enter drive letter to install Mirel and AI models (example: D): "
if not defined DRIVE goto ASK_DRIVE
set "DRIVE=%DRIVE::=%"
set "DRIVE=%DRIVE:\=%"
set "DRIVE=%DRIVE:/=%"
set "DRIVE=%DRIVE: =%"
set "DRIVE=%DRIVE:~0,1%"

if not exist "%DRIVE%:\" (
    echo.
    echo ERROR: Drive %DRIVE%:\ does not exist or is not accessible!
    echo.
    goto ASK_DRIVE
)

set "TARGET_DIR=%DRIVE%:\Mirel-3D"
set "OLLAMA_DIR=%TARGET_DIR%\ollama_models"
set "HF_DIR=%TARGET_DIR%\hf_cache"
set "TORCH_DIR=%TARGET_DIR%\torch_cache"
set "PIP_DIR=%TARGET_DIR%\pip_cache"
set "SRC_DIR=%~dp0"
if "%SRC_DIR:~-1%"=="\" set "SRC_DIR=%SRC_DIR:~0,-1%"

echo.
echo Everything will be stored on: %TARGET_DIR%
echo   - Ollama models (qwen2.5:7b ~4.7 GB): %OLLAMA_DIR%
echo   - Whisper cache (~460 MB):            %HF_DIR%
echo   - Pip cache:                          %PIP_DIR%
echo.

if not exist "%TARGET_DIR%" mkdir "%TARGET_DIR%"
if not exist "%TARGET_DIR%" (
    echo ERROR: Could not create folder %TARGET_DIR%!
    echo Check permissions on drive %DRIVE%:\ and try running as Administrator.
    pause
    exit /b 1
)
if not exist "%OLLAMA_DIR%" mkdir "%OLLAMA_DIR%"
if not exist "%HF_DIR%" mkdir "%HF_DIR%"
if not exist "%TORCH_DIR%" mkdir "%TORCH_DIR%"
if not exist "%PIP_DIR%" mkdir "%PIP_DIR%"

if /I "%SRC_DIR%"=="%TARGET_DIR%" goto SKIP_COPY
echo [0/5] Copying Mirel files to %TARGET_DIR%...
robocopy "%SRC_DIR%" "%TARGET_DIR%" /E /R:1 /W:1 /XD ".venv" "ollama_models" "hf_cache" "pip_cache" "__pycache__" /NFL /NDL /NJH /NJS /NC /NS
if errorlevel 8 (
    echo ERROR: Failed to copy files to %TARGET_DIR%!
    pause
    exit /b 1
)
:SKIP_COPY

cd /d "%TARGET_DIR%"

setx OLLAMA_MODELS "%OLLAMA_DIR%" >nul 2>&1
setx HF_HOME "%HF_DIR%" >nul 2>&1
setx TORCH_HOME "%TORCH_DIR%" >nul 2>&1
setx PIP_CACHE_DIR "%PIP_DIR%" >nul 2>&1
set "OLLAMA_MODELS=%OLLAMA_DIR%"
set "HF_HOME=%HF_DIR%"
set "TORCH_HOME=%TORCH_DIR%"
set "PIP_CACHE_DIR=%PIP_DIR%"
set "TMP_DIR=%TARGET_DIR%\tmp"
if not exist "%TMP_DIR%" mkdir "%TMP_DIR%"
set "TEMP=%TMP_DIR%"
set "TMP=%TMP_DIR%"

REM Bulletproof redirect: link C:\Users\<user>\.ollama\models -> chosen drive so Ollama ALWAYS stores models on %DRIVE%:
if not exist "%USERPROFILE%\.ollama" mkdir "%USERPROFILE%\.ollama"
if not exist "%USERPROFILE%\.ollama\models" (
    mklink /J "%USERPROFILE%\.ollama\models" "%OLLAMA_DIR%" >nul 2>&1
)

echo set "OLLAMA_MODELS=%OLLAMA_DIR%"> "%TARGET_DIR%\mirel_env.bat"
echo set "HF_HOME=%HF_DIR%">> "%TARGET_DIR%\mirel_env.bat"
echo set "TORCH_HOME=%TORCH_DIR%">> "%TARGET_DIR%\mirel_env.bat"
echo set "PIP_CACHE_DIR=%PIP_DIR%">> "%TARGET_DIR%\mirel_env.bat"

REM 1. Find compatible Python 3.11/3.12 (required for torch, PyQt6, onnxruntime, av) or install 3.12
set "PY_EXE="
for %%P in (
    "%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
    "%LOCALAPPDATA%\Programs\Python\Python311\python.exe"
    "C:\Program Files\Python312\python.exe"
    "C:\Program Files\Python311\python.exe"
) do (
    if not defined PY_EXE if exist %%P set "PY_EXE=%%~P"
)
if not defined PY_EXE (
    for /f "delims=" %%I in ('where python 2^>nul') do (
        if not defined PY_EXE (
            echo %%I | findstr /I "WindowsApps" >nul
            if errorlevel 1 (
                "%%I" -c "import sys; raise SystemExit(0 if sys.version_info[:2] in ((3,11),(3,12)) else 1)" >nul 2>&1
                if not errorlevel 1 set "PY_EXE=%%I"
            )
        )
    )
)
if not defined PY_EXE (
    py -3.12 -c "import sys" >nul 2>&1
    if not errorlevel 1 (
        for /f "delims=" %%I in ('py -3.12 -c "import sys; print(sys.executable)" 2^>nul') do set "PY_EXE=%%I"
    )
)
if not defined PY_EXE (
    py -3.11 -c "import sys" >nul 2>&1
    if not errorlevel 1 (
        for /f "delims=" %%I in ('py -3.11 -c "import sys; print(sys.executable)" 2^>nul') do set "PY_EXE=%%I"
    )
)
if not defined PY_EXE (
    echo [1/5] Compatible Python 3.12 not found. Installing Python 3.12 via winget...
    winget install -e --id Python.Python.3.12 --accept-package-agreements --accept-source-agreements
    for %%P in (
        "%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
        "C:\Program Files\Python312\python.exe"
    ) do (
        if not defined PY_EXE if exist %%P set "PY_EXE=%%~P"
    )
)
if not defined PY_EXE (
    echo ERROR: Python 3.12 is required for onnxruntime/torch/PyQt6!
    echo Download Python 3.12.x from https://www.python.org/downloads/ ^(check Add to PATH^) and re-run.
    pause
    exit /b 1
)
for %%D in ("%PY_EXE%") do set "PATH=%%~dpD;%%~dpDScripts;%PATH%"
echo [1/5] Compatible Python found: %PY_EXE%
REM 2. Check / install Ollama
where ollama >nul 2>&1
if errorlevel 1 (
    if exist "%LOCALAPPDATA%\Programs\Ollama\ollama.exe" (
        set "PATH=%LOCALAPPDATA%\Programs\Ollama;%PATH%"
    ) else (
        echo [2/5] Ollama not found. Installing Ollama via winget...
        winget install -e --id Ollama.Ollama --accept-package-agreements --accept-source-agreements
        if exist "%LOCALAPPDATA%\Programs\Ollama\ollama.exe" (
            set "PATH=%LOCALAPPDATA%\Programs\Ollama;%PATH%"
        )
    )
)
where ollama >nul 2>&1
if not errorlevel 1 (
    echo [2/5] Ollama found!
) else (
    echo [2/5] NOTE: Ollama not in PATH yet. After finishing, restart PC and run: ollama pull qwen2.5:7b
)

REM 3. Create config.json and memory.json from templates
echo [3/5] Preparing config and memory files...
if not exist config.json if exist config.example.json copy /Y config.example.json config.json >nul
if not exist memory.json if exist memory.example.json copy /Y memory.example.json memory.json >nul

REM 4. Create venv and install Python libraries
echo [4/5] Installing Python packages on %DRIVE%: (this may take 1-3 minutes)...
if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" -c "import sys; raise SystemExit(0 if sys.version_info[:2] in ((3,11),(3,12)) else 1)" >nul 2>&1
    if errorlevel 1 (
        echo [INFO] Removing incompatible .venv ^(need Python 3.11/3.12^)...
        rmdir /s /q ".venv" >nul 2>&1
    )
)
if not exist ".venv\Scripts\python.exe" (
    if exist ".venv" rmdir /s /q ".venv" >nul 2>&1
    "%PY_EXE%" -m venv .venv
    if errorlevel 1 (
        echo [WARN] Standard venv failed, retrying --without-pip + ensurepip...
        if exist ".venv" rmdir /s /q ".venv" >nul 2>&1
        "%PY_EXE%" -m venv --without-pip .venv
        if not errorlevel 1 (
            ".venv\Scripts\python.exe" -m ensurepip --upgrade
        )
    )
    if not exist ".venv\Scripts\python.exe" (
        echo ERROR: Failed to create Python virtual environment using "%PY_EXE%"!
        echo Try installing Python 3.12 from python.org with "Add python.exe to PATH".
        pause
        exit /b 1
    )
)
".venv\Scripts\python.exe" -m pip install --upgrade pip
".venv\Scripts\python.exe" -m pip install --prefer-binary numpy requests edge-tts sounddevice pillow pycaw comtypes pyautogui PyQt6 PyQt6-WebEngine torch
if errorlevel 1 (
    echo ERROR: Core Python packages failed to install. Check your internet connection.
    pause
    exit /b 1
)
".venv\Scripts\python.exe" -m pip install --prefer-binary --only-binary av "av>=12.0.0" "faster-whisper>=1.1.0"
if errorlevel 1 (
    echo [WARN] faster-whisper with PyAV wheel failed, trying --no-deps fallback...
    ".venv\Scripts\python.exe" -m pip install --prefer-binary ctranslate2 huggingface-hub tokenizers onnxruntime
    ".venv\Scripts\python.exe" -m pip install --no-deps "faster-whisper>=1.1.0"
)
".venv\Scripts\python.exe" -m pip install --prefer-binary piper-tts >nul 2>&1

set /p "BUILD_EXE=Build standalone mirel_3d.exe on %DRIVE%: right now? (y/n): "
if /I "%BUILD_EXE%"=="y" (
    call "%TARGET_DIR%\build_exe.bat"
)

REM 5. Download local AI models (qwen2.5:7b + vision qwen2.5vl:3b) directly into %OLLAMA_DIR%
echo [5/5] Downloading local AI brain + vision (qwen2.5:7b + qwen2.5vl:3b) to %OLLAMA_DIR%...
where ollama >nul 2>&1
if not errorlevel 1 (
    taskkill /IM "ollama app.exe" /F >nul 2>&1
    taskkill /IM ollama.exe /F >nul 2>&1
    timeout /t 2 /nobreak >nul
    start "" /B ollama serve >nul 2>&1
    timeout /t 4 /nobreak >nul
    ollama pull qwen2.5:7b
    ollama pull qwen2.5vl:3b
) else (
    echo NOTE: Restart PC and run: ollama pull qwen2.5:7b ^&^& ollama pull qwen2.5vl:3b
)

echo.
echo === Done! Mirel 3D installed on %TARGET_DIR% ===
echo Next time run: %TARGET_DIR%\start-mirel.bat
echo Launching Mirel 3D...
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
".venv\Scripts\python.exe" mirel_3d.py
pause
