@echo off
rem KC-1957 ?????? ?? ????
setlocal
cd /d "%~dp0"
if exist ".deps" (
    set "PYTHONPATH=%CD%;%CD%\.deps"
) else (
    set "PYTHONPATH=%CD%"
)
python main.py %*
if errorlevel 1 pause
