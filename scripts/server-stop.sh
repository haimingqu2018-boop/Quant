#!/bin/bash
# 停止量化 Web 服务
# Usage: ./scripts/server-stop.sh [port]

PORT=${1:-8000}

echo "=== 停止量化 Web 服务 ==="
echo ""

# 找到监听指定端口的进程
LISTENING=$(netstat -ano 2>/dev/null | grep ":${PORT}.*LISTENING")
if [ -z "$LISTENING" ]; then
    echo "服务未在端口 ${PORT} 运行"
    exit 0
fi

PID=$(echo "$LISTENING" | awk '{print $5}')
echo "找到服务进程: PID ${PID}"

# 杀掉进程
taskkill //PID "$PID" //F > /dev/null 2>&1
if [ $? -eq 0 ]; then
    echo "✅ 服务已停止"
else
    # 尝试用 kill 命令
    kill "$PID" 2>/dev/null
    sleep 1
    if ! netstat -ano 2>/dev/null | grep -q ":${PORT}.*LISTENING"; then
        echo "✅ 服务已停止"
    else
        echo "❌ 停止失败，请手动执行: taskkill /PID ${PID} /F"
        exit 1
    fi
fi
