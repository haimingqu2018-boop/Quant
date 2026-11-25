@echo off
REM Stop quant web server
REM Usage: scripts\server-stop.bat [port]

setlocal
set PORT=%1
if "%PORT%"=="" set PORT=8000

echo === Stop Quant Web Server ===
echo.

REM Find process listening on the port
set PID=
for /f "tokens=5" %%a in ('netstat -ano ^| findstr :%PORT% ^| findstr LISTENING') do set PID=%%a

if "%PID%"=="" (
    echo Server is not running on port %PORT%
    exit /b 0
)

echo Found server process: PID %PID%

REM Kill the process
taskkill /PID %PID% /F >nul 2>&1
if %errorlevel%==0 (
    echo [OK] Server stopped
) else (
    echo [FAIL] Could not stop server. Try manually: taskkill /PID %PID% /F
    exit /b 1
)
endlocal
