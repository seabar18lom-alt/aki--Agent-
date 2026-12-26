@echo off
setlocal EnableExtensions
cd /d "%~dp0"

echo ==================================================
echo [aki-agent v0.3.0] Windows Installer (batfix)
echo ==================================================

set "PY_CMD="
where py >nul 2>nul
if errorlevel 1 goto check_python
py -3.11 -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>nul
if errorlevel 1 goto check_python
set "PY_CMD=py -3.11"
goto have_python

:check_python
where python >nul 2>nul
if errorlevel 1 goto no_python
python -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>nul
if errorlevel 1 goto old_python
set "PY_CMD=python"
goto have_python

:no_python
echo [ERROR] Python 3.11 was not found.
echo Please install Python 3.11.9 and check "Add Python to PATH" / Python Launcher.
pause
exit /b 1

:old_python
echo [ERROR] Python 3.10+ is required, avoiding Microsoft Store stub. Recommended: 3.11.9.
pause
exit /b 1

:have_python
echo Using interpreter: %PY_CMD%

if exist ".venv\Scripts\python.exe" goto reuse_venv
echo [1/4] Creating virtual environment...
%PY_CMD% -m venv .venv
if errorlevel 1 goto venv_fail
goto step2

:reuse_venv
echo [1/4] Existing .venv found. Reusing it.

:step2
echo [2/4] Upgrading pip and installing dependencies...
".venv\Scripts\python.exe" -m pip install --upgrade pip
if errorlevel 1 echo [WARN] pip upgrade failed. Continuing with existing pip...

".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 goto pip_fail

echo [3/4] Initializing local config files if missing...
if not exist "config\agent.json" copy "config\agent.example.json" "config\agent.json" >nul
if not exist "config\persona.aki.json" copy "config\persona.aki.example.json" "config\persona.aki.json" >nul

echo [4/4] Running environment check...
chcp 65001 >nul
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
".venv\Scripts\python.exe" check_env.py

echo.
echo [DONE] Installation finished. Run run.bat to start aki-agent.
pause
exit /b 0

:venv_fail
echo [ERROR] Failed to create .venv.
pause
exit /b 1

:pip_fail
echo [ERROR] Failed to install packages from requirements.txt.
pause
exit /b 1
