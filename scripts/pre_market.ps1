# Pre-market check: one read-only command, run before the open (scheduled for 09:05).
# Scheduling lives in scripts\register_task.ps1 (-Phase pre); this script does not schedule itself.
# ASCII only on purpose: Windows PowerShell 5.1 misreads UTF-8 files without a BOM.
#
# Contract with `quant pre-market` (implemented on the Python side):
#   exit 0 = nothing needs a human (this includes "today is not a trading day")
#   exit 1 = there is something a human has to handle
# The command is read-only: no network, no data writes, no tickets, no orders.
#
# LOG RULE (keep docs and tests in sync with this):
#   - exit code 1                                -> full output goes to logs\daily\pre_<stamp>.log
#   - exit code 0 AND today is a trading day     -> same, a log file is written
#   - exit code 0 AND today is NOT a trading day -> NO pre_*.log at all (no noise), only one
#     timestamp line appended to logs\daily\pre_last.txt
#   - any other exit code (2 and up, e.g. quant.exe missing) -> log file too, code passed through
# The quiet branch is decided by the local calendar BEFORE calling quant, so it needs no parsing
# of the command output; `quant pre-market` itself exits 0 quietly on non-trading days too, so the
# two sides agree. A day passed with -Date that turns out to be a non-trading day takes the same
# quiet path: nothing to log, exit 0.
# "Today is not a trading day" is decided by reading the local calendar with the project's own
# venv python (same calendar module `quant` uses). If the calendar cannot be read or the answer is
# ambiguous, we treat the day as a trading day, so a real problem always leaves a log behind.

param(
    [string]$Date = ""            # yyyy-MM-dd; empty means today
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
$lastFile = Join-Path $logDir "pre_last.txt"

$quant = Join-Path $root ".venv\Scripts\quant.exe"
if (-not (Test-Path $quant)) {
    # Not a quiet case: leave a log so Task Scheduler's last run result can be explained.
    $missingLog = Join-Path $logDir "pre_$stamp.log"
    "quant.exe not found at $quant. Run 'uv sync' in $root first." | Out-File -FilePath $missingLog -Encoding utf8
    Write-Output "quant.exe not found at $quant. See $missingLog"
    exit 2
}

$dayText = if ($Date -ne "") { $Date } else { Get-Date -Format "yyyy-MM-dd" }

# Scratch file for the read-only calendar probe; cleaned up in a finally block below.
$probePy = Join-Path $env:TEMP ("quant_pre_market_calendar_probe_{0}_{1}.py" -f $PID, (Get-Random))

# Read-only helper: ask the local calendar about that one day. Prints exactly one word:
# yes / no / unknown. Same module `quant` itself uses (src/quant/data/calendar.py), so the answer
# cannot drift, and the date is passed as argv - no quoting of user input into Python source.
$probe = @'
import sys
from quant.data import calendar as c
try:
    d = __import__("pandas").Timestamp(sys.argv[1]).date()
    # require_covered raises when the calendar stops before that day: "no data" must print
    # "unknown", not "no" - otherwise an expired calendar silently skips the whole check.
    c.require_covered(d)
    print("yes" if c.is_trading_day(d) else "no")
except Exception:
    print("unknown")
'@

$py = Join-Path $root ".venv\Scripts\python.exe"
$answer = "unknown"
if (Test-Path $py) {
    try {
        # UTF-8 no-BOM bytes: PS 5.1's Out-File -Encoding utf8 would add a BOM python cannot read.
        [System.IO.File]::WriteAllBytes($probePy, [System.Text.Encoding]::UTF8.GetBytes($probe))
        $lines = & $py $probePy $dayText 2>&1
        # Newline-joined and compared as ONE whole line: a traceback that happens to contain the
        # letters "no" must never be readable as "not a trading day".
        $answer = (($lines | ForEach-Object { "$_" }) -join "`n")
    } catch {
        $answer = ""
    } finally {
        Remove-Item -LiteralPath $probePy -Force -ErrorAction SilentlyContinue
    }
}
# Only a probe whose entire output is the single word "no" may silence the run. Anything else
# (a crash, an unexpected word, an empty answer) means "probably a trading day", so a real
# problem always leaves a log behind instead of being swallowed.
$isTradingDay = ($answer.Trim().ToLower() -ne "no")

$arguments = @("pre-market")
if ($Date -ne "") { $arguments += @("--date", $Date) }

$code = 2
if (-not $isTradingDay) {
    # Quiet case: weekend / holiday. No log file, one timestamp line.
    "[$(Get-Date -Format s)] not a trading day ($dayText), pre-market skipped (exit 0)" |
        Out-File -FilePath $lastFile -Encoding utf8 -Append
    Write-Output "Not a trading day ($dayText). Nothing to do, no log written."
    $code = 0
} else {
    $log = Join-Path $logDir "pre_$stamp.log"
    "[$(Get-Date -Format s)] quant $($arguments -join ' ')" | Out-File -FilePath $log -Encoding utf8
    & $quant @arguments 2>&1 | Out-File -FilePath $log -Encoding utf8 -Append
    $code = $LASTEXITCODE
    "[$(Get-Date -Format s)] exit code $code" | Out-File -FilePath $log -Encoding utf8 -Append
    "[$(Get-Date -Format s)] exit code $code, log $log" |
        Out-File -FilePath $lastFile -Encoding utf8 -Append

    if ($code -ne 0) {
        Write-Output "pre-market finished with exit code $code. See $log"
    } else {
        Write-Output "pre-market OK. Log: $log"
    }
}

# Pass the exit code on, so Task Scheduler's "Last Run Result" shows whether attention is needed.
exit $code
