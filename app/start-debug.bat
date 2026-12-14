@echo off
rem Select Tools - debug launcher (keeps the console and its log output)
setlocal
cd /d "%~dp0"
python "%~dp0run.py" --debug
endlocal
pause
