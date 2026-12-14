@echo off
rem Select Tools - silent launcher (no console window)
setlocal
cd /d "%~dp0"

rem Resolve the real pythonw.exe next to the active interpreter
rem (avoids the Microsoft Store app-execution-alias stub process).
set "PYW="
for /f "usebackq delims=" %%i in (`python -c "import sys,os;p=os.path.join(os.path.dirname(sys.executable),'pythonw.exe');print(p if os.path.exists(p) else sys.executable)"`) do set "PYW=%%i"

if not defined PYW (
    echo [Select Tools] Python not found. Please install Python 3.10+ and add it to PATH.
    pause
    exit /b 1
)

start "" "%PYW%" "%~dp0run.py"
endlocal
