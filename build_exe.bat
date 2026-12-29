@echo off
title Mirel 3D - Build Windows EXE
cd /d "%~dp0"

echo ==================================================
echo   Mirel 3D - PyInstaller EXE Builder
echo ==================================================
echo.

set "PY_EXE="
if exist ".venv\Scripts\python.exe" set "PY_EXE=.venv\Scripts\python.exe"
if not defined PY_EXE (
    where python >nul 2>&1 && set "PY_EXE=python"
)
if not defined PY_EXE (
    echo ERROR: Python not found! Install Python 3.12 or run install_windows_choose_drive.bat first.
    pause
    exit /b 1
)

echo [1/4] Checking PyInstaller...
"%PY_EXE%" -m PyInstaller --version >nul 2>&1
if errorlevel 1 (
    echo Installing PyInstaller...
    "%PY_EXE%" -m pip install pyinstaller
    if errorlevel 1 (
        echo ERROR: Failed to install PyInstaller.
        pause
        exit /b 1
    )
)

echo [2/4] Building mirel_3d.exe (this may take 1-4 minutes)...
"%PY_EXE%" -m PyInstaller --clean -y mirel_3d.spec
if errorlevel 1 (
    echo ERROR: PyInstaller build failed!
    pause
    exit /b 1
)

echo [3/4] Assembling portable folder dist\Mirel-3D\...
if not exist "dist\Mirel-3D" mkdir "dist\Mirel-3D"
if not exist "dist\Mirel-3D\config" mkdir "dist\Mirel-3D\config"
if not exist "dist\Mirel-3D\windows" mkdir "dist\Mirel-3D\windows"
if not exist "dist\Mirel-3D\assets\models" mkdir "dist\Mirel-3D\assets\models"
copy /Y "dist\mirel_3d.exe" "dist\Mirel-3D\mirel_3d.exe" >nul
copy /Y "Mirel.bat" "dist\Mirel-3D\Mirel.bat" >nul
copy /Y "README.md" "dist\Mirel-3D\README.md" >nul
copy /Y "config.example.json" "dist\Mirel-3D\config.example.json" >nul
copy /Y "memory.example.json" "dist\Mirel-3D\memory.example.json" >nul
if exist "windows\*" xcopy /E /I /Y "windows" "dist\Mirel-3D\windows" >nul
if exist "config\app_aliases.json" copy /Y "config\app_aliases.json" "dist\Mirel-3D\config\app_aliases.json" >nul
if not exist "dist\Mirel-3D\memory.json" copy /Y "memory.example.json" "dist\Mirel-3D\memory.json" >nul

echo [4/4] Verifying build...
if not exist "dist\Mirel-3D\mirel_3d.exe" (
    echo ERROR: mirel_3d.exe was not created!
    pause
    exit /b 1
)

echo.
echo === Done! Portable folder: dist\Mirel-3D\ ===
echo Copy dist\Mirel-3D\ to D:\Mirel-3D\ and run Mirel.bat.
pause
