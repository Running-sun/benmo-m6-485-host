@echo off
setlocal
cd /d "%~dp0"
set "PYW=D:\Anaconda3-2024.02-1\pythonw.exe"
if exist "%PYW%" (
    start "" "%PYW%" "m6_host.py"
    exit /b 0
)
where pythonw >nul 2>nul && (
    start "" pythonw "m6_host.py"
    exit /b 0
)
echo pythonw not found. Use the .exe instead.
pause
