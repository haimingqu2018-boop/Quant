# Daily job: update data, validate, advance accounts, verify, write reports.
# Run after the close (data sources finish updating in the evening).
# ASCII only on purpose: Windows PowerShell 5.1 misreads UTF-8 files without a BOM.

param(
    [string]$Date = "",          # yyyy-MM-dd; empty means today
    [switch]$NoFetch             # skip network update, rebuild from local raw data
)

$ErrorActionPreference = "Continue"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

$env:PYTHONUTF8 = "1"
$env:PYTHONIOENCODING = "utf-8"
$env:COLUMNS = "160"
# quant prints UTF-8. Tell PowerShell to decode it as UTF-8, otherwise the log is unreadable.
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$OutputEncoding = [System.Text.Encoding]::UTF8

$logDir = Join-Path $root "logs\daily"
New-Item -ItemType Directory -Force -Path $logDir | Out-Null
$stamp = Get-Date -Format "yyyyMMdd_HHmmss"
$log = Join-Path $logDir "run_$stamp.log"

$quant = Join-Path $root ".venv\Scripts\quant.exe"
if (-not (Test-Path $quant)) {
    "quant.exe not found at $quant. Run 'uv sync' in $root first." | Tee-Object -FilePath $log
    exit 2
}

$arguments = @("run-daily")
if ($Date -ne "") { $arguments += @("--date", $Date) }
if ($NoFetch) { $arguments += "--no-fetch" }

"[$(Get-Date -Format s)] quant $($arguments -join ' ')" | Out-File -FilePath $log -Encoding utf8
& $quant @arguments 2>&1 | Out-File -FilePath $log -Encoding utf8 -Append
$code = $LASTEXITCODE
"[$(Get-Date -Format s)] exit code $code" | Out-File -FilePath $log -Encoding utf8 -Append

# Exit code 1 means something needs attention (data validation failed, fills missing,
# or the replay check found a mismatch). The details are in the log and in the HTML report.
if ($code -ne 0) {
    Write-Output "run-daily finished with exit code $code. See $log"
} else {
    Write-Output "run-daily OK. Log: $log"
}
# Pass the exit code on, so Task Scheduler's "Last Run Result" shows whether attention is needed.
exit $code
