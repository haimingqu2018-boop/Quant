@echo off
REM 停止量化 Web 服务
REM Usage: scripts\server-stop.bat [port]

setlocal
set PORT=%1
if "%PORT%"=="" set PORT=8000

echo === 停止量化 Web 服务 ===
echo.

REM 找到监听指定端口的进程
set PID=
for /f "tokens=5" %%a in ('netstat -ano ^| findstr :%PORT% ^| findstr LISTENING') do set PID=%%a

if "%PID%"=="" (
    echo 服务未在端口 %PORT% 运行
    exit /b 0
)

echo 找到服务进程: PID %PID%

REM 杀掉进程
taskkill /PID %PID% /F >nul 2>&1
if %errorlevel%==0 (
    echo [OK] 服务已停止
) else (
    echo [!!] 停止失败，请手动执行: taskkill /PID %PID% /F
    exit /b 1
)
endlocal
