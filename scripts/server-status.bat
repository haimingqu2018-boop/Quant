@echo off
REM Check quant web server status
REM Usage: scripts\server-status.bat [port]

setlocal
set PORT=%1
if "%PORT%"=="" set PORT=8000

echo === Quant Web Server Status ===
echo.

REM Check if port is listening
set PID=
for /f "tokens=5" %%a in ('netstat -ano ^| findstr :%PORT% ^| findstr LISTENING') do set PID=%%a

if "%PID%"=="" (
    echo Status: NOT RUNNING
    echo Port %PORT% has no listener
    exit /b 1
)

echo Status: RUNNING
echo Port:   %PORT%
echo PID:    %PID%

REM Check HTTP response
echo.
for /f %%a in ('curl -s -o nul -w "%%{http_code}" http://127.0.0.1:%PORT%/') do set HTTP=%%a
if "%HTTP%"=="200" (
    echo HTTP:   OK - %HTTP%
    echo URL:    http://127.0.0.1:%PORT%
) else (
    echo HTTP:   ERROR - %HTTP%
)

echo.
echo Stop server: scripts\server-stop.bat
endlocal
