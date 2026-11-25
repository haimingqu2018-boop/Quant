# 账户数据自动备份脚本
# 使用 robocopy 备份 data/, runs/, research/ 到指定目标路径
# 通过 Windows 任务计划程序定期执行

param(
    [string]$Target = "D:\quant_backup",  # 备份目标路径（可配置）
    [switch]$DryRun                          # 模拟运行，不实际复制
)

# 确保日志目录存在
$logDir = Join-Path $PSScriptRoot "..\logs\backup"
if (-not (Test-Path $logDir)) {
    New-Item -ItemType Directory -Path $logDir -Force | Out-Null
}

# 日志文件按时间戳命名
$timestamp = Get-Date -Format "yyyyMMdd_HHmmss"
$logFile = Join-Path $logDir "backup_$timestamp.log"

# 要备份的目录列表
$sourceDirs = @("data", "runs", "research")

# 项目根目录
$root = Split-Path -Parent $PSScriptRoot

Write-Output "=== 备份开始: $timestamp ===" | Tee-Object -FilePath $logFile
Write-Output "目标路径: $Target" | Tee-Object -FilePath $logFile -Append

$overallStart = Get-Date
$successCount = 0
$failCount = 0

foreach ($dir in $sourceDirs) {
    $src = Join-Path $root $dir
    $dst = Join-Path $Target $dir

    if (-not (Test-Path $src)) {
        $msg = "[跳过] 源目录不存在: $src"
        Write-Output $msg | Tee-Object -FilePath $logFile -Append
        continue
    }

    # 确保目标目录存在
    if (-not (Test-Path $dst)) {
        New-Item -ItemType Directory -Path $dst -Force | Out-Null
    }

    $msg = "[备份] $dir -> $dst"
    Write-Output $msg | Tee-Object -FilePath $logFile -Append

    # robocopy 参数说明:
    #   /MIR   - 镜像模式（同步删除目标端多余文件）
    #   /R:3   - 重试 3 次
    #   /W:5   - 重试间隔 5 秒
    #   /NP    - 不显示进度百分比（日志更干净）
    #   /LOG+  - 追加到日志文件
    #   /NDL   - 不记录目录名（减少日志量）
    #   /NC    - 不记录文件类名
    #   /NS    - 不记录文件大小
    $robocopyArgs = @($src, $dst, "/MIR", "/R:3", "/W:5", "/NP", "/NDL", "/NC", "/NS")

    if ($DryRun) {
        $robocopyArgs += "/L"  # /L 表示模拟运行
    }

    $robocopyArgs += "/LOG+:$logFile"

    & robocopy @robocopyArgs
    $exitCode = $LASTEXITCODE

    # robocopy 退出码: 0-7 表示成功（有位标志）
    if ($exitCode -le 7) {
        $msg = "[成功] $dir (退出码: $exitCode)"
        $successCount++
    } else {
        $msg = "[失败] $dir (退出码: $exitCode)"
        $failCount++
    }
    Write-Output $msg | Tee-Object -FilePath $logFile -Append
}

$overallEnd = Get-Date
$duration = $overallEnd - $overallStart
$msg = "=== 备份完成: $(Get-Date -Format 'yyyyMMdd_HHmmss') ==="
Write-Output $msg | Tee-Object -FilePath $logFile -Append
$msg = "成功: $successCount, 失败: $failCount, 耗时: $([math]::Round($duration.TotalSeconds, 1)) 秒"
Write-Output $msg | Tee-Object -FilePath $logFile -Append

# 如果有失败，返回非零退出码
if ($failCount -gt 0) {
    exit 1
}
exit 0
