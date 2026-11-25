#!/bin/bash
# 检查量化 Web 服务状态
# Usage: ./scripts/server-status.sh

PORT=${1:-8000}
HOST="127.0.0.1"

echo "=== 量化 Web 服务状态 ==="
echo ""

# 检查端口是否监听
LISTENING=$(netstat -ano 2>/dev/null | grep ":${PORT}.*LISTENING")
if [ -n "$LISTENING" ]; then
    PID=$(echo "$LISTENING" | awk '{print $5}')
    echo "状态: ✅ 运行中"
    echo "端口: ${PORT}"
    echo "PID:  ${PID}"
else
    echo "状态: ❌ 未运行"
    echo "端口: ${PORT} 无监听"
    exit 1
fi

# 检查 HTTP 响应
echo ""
HTTP_CODE=$(curl -s -o /dev/null -w "%{http_code}" "http://${HOST}:${PORT}/" 2>/dev/null)
if [ "$HTTP_CODE" = "200" ]; then
    echo "HTTP: ✅ 正常响应 (${HTTP_CODE})"
    echo "地址: http://${HOST}:${PORT}"
else
    echo "HTTP: ⚠️  异常 (${HTTP_CODE})"
fi

echo ""
echo "停止服务: ./scripts/server-stop.sh"
