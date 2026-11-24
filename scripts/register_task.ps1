# Registers the Windows scheduled tasks that drive the daily cycle.
# NOTHING is registered until YOU run this script - it never runs by itself, and the quant
# system itself has no idea that Windows task scheduling exists.
#
#   .\scripts\register_task.ps1                          # LEGACY default: one task "QuantDaily"
#                                                        # at 18:30 running run_daily.ps1 - exactly
#                                                        # what earlier versions did, unchanged
#   .\scripts\register_task.ps1 -Phase pre               # only QuantDailyPre  at 09:05 (-PreTime)
#   .\scripts\register_task.ps1 -Phase post              # only QuantDailyPost at 18:30 (-Time)
#   .\scripts\register_task.ps1 -Phase post -Time "19:00"
#   .\scripts\register_task.ps1 -Phase both              # both new tasks, their own default times
#
# Task names: QuantDaily (legacy, no -Phase), QuantDailyPre (pre-market check, read-only) and
# QuantDailyPost (the daily flow). Running this script with -Phase never modifies or removes the
# older "QuantDaily" task - a task is only created/overwritten when you ask for its exact name.
# To retire one:
#   Unregister-ScheduledTask -TaskName "QuantDaily"     -Confirm:$false
#   Unregister-ScheduledTask -TaskName "QuantDailyPre"  -Confirm:$false
#   Unregister-ScheduledTask -TaskName "QuantDailyPost" -Confirm:$false
#
# ASCII only on purpose: Windows PowerShell 5.1 misreads UTF-8 files without a BOM (see run_daily.ps1).

param(
    [ValidateSet("", "pre", "post", "both")]
    [string]$Phase = "",           # empty keeps the original single-task behaviour (QuantDaily)
    [string]$Time = "18:30",       # post/legacy time; pre uses 09:05 unless -PreTime says otherwise
    [string]$PreTime = "09:05",    # before the open; the check is read-only, so a wrong time is harmless
    [string]$TaskName = ""         # overrides the task name of the phase actually registered
)

# Legacy defaults kept from the version that registered the running QuantDaily task:
#   [string]$Time = "18:30"          -> unchanged literal, still the post-close time
#   [string]$TaskName = "QuantDaily" -> now derived below, same result when -Phase is empty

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

$postDescription = "Quant daily job: update data, advance paper/live accounts, write reports"
$preDescription = "Quant pre-market check (read-only): trading day, unacked errors, expected tickets, missing fills"

if ($Phase -eq "") {
    # Legacy branch: task name QuantDaily, run_daily.ps1, -Time default 18:30. Do not change these
    # three facts - the task the user already registered relies on them (completion criterion 5).
    $name = if ($TaskName -ne "") { $TaskName } else { "QuantDaily" }
    Register-QuantTask -TaskName $name -ScriptFile "run_daily.ps1" -At $Time -Description $postDescription
} elseif ($Phase -eq "post") {
    $name = if ($TaskName -ne "") { $TaskName } else { "QuantDailyPost" }
    Register-QuantTask -TaskName $name -ScriptFile "run_daily.ps1" -At $Time -Description $postDescription
} elseif ($Phase -eq "pre") {
    $name = if ($TaskName -ne "") { $TaskName } else { "QuantDailyPre" }
    Register-QuantTask -TaskName $name -ScriptFile "pre_market.ps1" -At $PreTime -Description $preDescription
} else {
    # both: each phase keeps its own parameter (-PreTime / -Time).
    $preName = if ($TaskName -ne "") { "$TaskName" + "Pre" } else { "QuantDailyPre" }
    $postName = if ($TaskName -ne "") { "$TaskName" + "Post" } else { "QuantDailyPost" }
    Register-QuantTask -TaskName $preName -ScriptFile "pre_market.ps1" -At $PreTime -Description $preDescription
    Register-QuantTask -TaskName $postName -ScriptFile "run_daily.ps1" -At $Time -Description $postDescription
}

Write-Output "Holidays are handled by the jobs themselves (non-trading days are skipped quietly)."
Write-Output "Pre-market exit code 1 means something needs a human - check Task Scheduler's Last Run Result."
