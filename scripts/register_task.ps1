# Registers the Windows scheduled tasks that drive the daily cycle.
# NOTHING is registered until YOU run this script - it never runs by itself, and the quant
# system itself has no idea that Windows task scheduling exists.
#
#   .\scripts\register_task.ps1                      # both phases (09:05 pre, 18:30 post)
#   .\scripts\register_task.ps1 -Phase pre           # only the pre-market check
#   .\scripts\register_task.ps1 -Phase post -Time "19:00"
#
# Task names are fixed: QuantDailyPre (pre-market, read-only) and QuantDailyPost (the daily
# flow). The older task name "QuantDaily", registered by earlier versions of this script, is
# left completely alone - this script never touches a task it did not create. To retire it:
#   Unregister-ScheduledTask -TaskName "QuantDaily" -Confirm:$false
# To retire either of the new ones:
#   Unregister-ScheduledTask -TaskName "QuantDailyPre"  -Confirm:$false
#   Unregister-ScheduledTask -TaskName "QuantDailyPost" -Confirm:$false
#
# ASCII only on purpose: Windows PowerShell 5.1 misreads UTF-8 files without a BOM (see run_daily.ps1).

param(
    [ValidateSet("pre", "post", "both")]
    [string]$Phase = "both",
    [string]$PreTime = "09:05",    # before the open; the check is read-only, so a wrong time is harmless
    [string]$Time = "18:30",       # after the close; data sources are usually complete by early evening
    [string]$PreTaskName = "QuantDailyPre",
    [string]$PostTaskName = "QuantDailyPost"
)

$root = Split-Path -Parent $PSScriptRoot
$powershell = Join-Path $env:SystemRoot "System32\WindowsPowerShell\v1.0\powershell.exe"

function Register-QuantTask {
    param(
        [string]$TaskName,
        [string]$ScriptFile,
        [string]$At,
        [string]$Description
    )
    $script = Join-Path $root "scripts\$ScriptFile"
    if (-not (Test-Path $script)) {
        Write-Output "MISSING SCRIPT: $script"
        exit 1
    }
    # Full path to powershell.exe on purpose: on this machine a bare "powershell.exe" is not
    # resolvable by Task Scheduler (the task failed with 0x80070002, file not found).
    $action = New-ScheduledTaskAction -Execute $powershell `
        -Argument "-NoProfile -ExecutionPolicy Bypass -File `"$script`"" -WorkingDirectory $root
    $trigger = New-ScheduledTaskTrigger -Weekly `
        -DaysOfWeek Monday, Tuesday, Wednesday, Thursday, Friday -At $At
    # StartWhenAvailable: if the PC was off at the scheduled time, run at the next opportunity.
    # Both jobs are safe to run late or twice: processed days are never recomputed, and the
    # pre-market check only reads.
    $settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -DontStopIfGoingOnBatteries `
        -AllowStartIfOnBatteries -ExecutionTimeLimit (New-TimeSpan -Hours 1)
    Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger `
        -Settings $settings -Description $Description -Force | Out-Null
    Write-Output "Registered '$TaskName' at $At on weekdays -> $script"
    Write-Output "  $Description"
}

if ($Phase -in @("pre", "both")) {
    Register-QuantTask -TaskName $PreTaskName -ScriptFile "pre_market.ps1" -At $PreTime `
        -Description "Quant pre-market check (read-only): trading day, unacked errors, expected tickets, missing fills"
}
if ($Phase -in @("post", "both")) {
    Register-QuantTask -TaskName $PostTaskName -ScriptFile "run_daily.ps1" -At $Time `
        -Description "Quant daily job: update data, advance paper/live accounts, write reports"
}

Write-Output "Holidays are handled by the jobs themselves (non-trading days are skipped quietly)."
Write-Output "Pre-market exit code 1 means something needs a human - check Task Scheduler's Last Run Result."
