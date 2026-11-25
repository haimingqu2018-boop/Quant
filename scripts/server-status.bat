@echo off
REM 检查量化 Web 服务状态
REM Usage: scripts\server-status.bat [port]

setlocal
set PORT=%1
if "%PORT%"=="" set PORT=8000

echo === 量化 Web 服务状态 ===
echo.

REM 检查端口是否监听
for /f "tokens=5" %%a in ('netstat -ano ^| findstr :%PORT% ^| findstr LISTENING') do (
    set PID=%%a
    goto :found
)
echo 状态: X 未运行
echo 端口: %PORT% 无监听
exit /b 1

:found
echo 状态: [OK] 运行中
echo 端口: %PORT%
echo PID:  %PID%

REM 检查 HTTP 响应
echo.
for /f %%a in ('curl -s -o nul -w "%%{http_code}" http://127.0.0.1:%PORT%/') do set HTTP=%%a
if "%HTTP%"=="200" (
    echo HTTP: [OK] 正常响应 (%HTTP%^)
    echo 地址: http://127.0.0.1:%PORT%
) else (
    echo HTTP: [!!] 异常 (%HTTP%^)
)

echo.
echo 停止服务: scripts\server-stop.bat
endlocal
