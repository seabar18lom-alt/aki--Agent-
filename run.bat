@echo off
setlocal EnableExtensions
cd /d "%~dp0"

rem If CLI arguments are provided, run CLI mode in this console.
if not "%~1"=="" (
    if not exist ".venv\Scripts\python.exe" (
        echo [ERROR] Virtual environment (.venv) not found. Please run install.bat first.
        pause
        exit /b 1
    )
    chcp 65001 >nul
    set "PYTHONUTF8=1"
    set "PYTHONIOENCODING=utf-8"
    ".venv\Scripts\python.exe" -m aki_agent.cli %*
    set "EXIT_CODE=%ERRORLEVEL%"
    echo.
    pause
    exit /b %EXIT_CODE%
)

rem No arguments: single-launch windowless tray mode.
if exist "dist\AkiAgent.exe" (
    start "" "%~dp0dist\AkiAgent.exe"
    exit /b 0
)

if exist ".venv\Scripts\pythonw.exe" (
    set "PYTHONUTF8=1"
    set "PYTHONIOENCODING=utf-8"
    start "" "%~dp0.venv\Scripts\pythonw.exe" "%~dp0run_tray.py"
    exit /b 0
)

echo [ERROR] Neither dist\AkiAgent.exe nor .venv\Scripts\pythonw.exe was found.
echo Please run install.bat first (and optionally build_exe.bat).
pause
exit /b 1
