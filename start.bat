@echo off
title ReelCraft Studio
cd /d "%~dp0"
where ffmpeg >nul 2>nul
if errorlevel 1 (
    echo FFmpeg not found. Installing with winget...
    winget install -e --id Gyan.FFmpeg --accept-source-agreements --accept-package-agreements
    echo Please CLOSE this window and run start.bat again so PATH refreshes.
    pause
    exit /b 1
)
python run.py
if %ERRORLEVEL% NEQ 0 (
    echo.
    echo Press any key to exit...
    pause >nul
)
