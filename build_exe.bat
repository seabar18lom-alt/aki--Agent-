@echo off
setlocal EnableExtensions
cd /d "%~dp0"

if not exist "outputs\logs" mkdir "outputs\logs"
set "BUILD_LOG=outputs\logs\build_exe.log"

echo ==================================================
echo [aki-agent v0.4.1] Build Windows AkiAgent.exe
echo Log file: %BUILD_LOG%
echo ==================================================

echo [aki-agent v0.4.1] Build started > "%BUILD_LOG%"

if not exist ".venv\Scripts\python.exe" (
    echo [ERROR] Virtual environment ^(.venv^) not found.
    echo Please run install.bat first.
    echo [ERROR] Virtual environment not found. >> "%BUILD_LOG%"
    pause
    exit /b 1
)

echo [1/3] Installing PySide6 and PyInstaller into .venv...
".venv\Scripts\python.exe" -m pip install --upgrade "PySide6>=6.6" "pyinstaller>=6.6" >> "%BUILD_LOG%" 2>&1
if errorlevel 1 (
    echo [ERROR] Failed to install PySide6/PyInstaller. Last log lines:
    powershell -NoProfile -Command "Get-Content -Path '%BUILD_LOG%' -Tail 15"
    pause
    exit /b 1
)

echo [2/3] Building dist\AkiAgent.exe (console=False)...
".venv\Scripts\python.exe" -m PyInstaller --noconfirm --clean AkiAgent.spec >> "%BUILD_LOG%" 2>&1
if errorlevel 1 (
    echo [ERROR] PyInstaller build failed. Last log lines:
    powershell -NoProfile -Command "Get-Content -Path '%BUILD_LOG%' -Tail 20"
    echo Full log saved at: %BUILD_LOG%
    pause
    exit /b 1
)

echo [3/3] Checking output...
if exist "dist\AkiAgent.exe" (
    echo [OK] Build succeeded: dist\AkiAgent.exe
    echo Copy config\agent.json and memory\ alongside AkiAgent.exe only if moving it.
) else (
    echo [WARN] dist\AkiAgent.exe was not found. Check %BUILD_LOG%.
)
echo.
pause
