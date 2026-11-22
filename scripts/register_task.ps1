# Registers a Windows scheduled task that runs scripts\run_daily.ps1 on weekdays.
# Nothing is registered until YOU run this script. To remove the task later:
#   Unregister-ScheduledTask -TaskName "QuantDaily" -Confirm:$false
# ASCII only on purpose (see run_daily.ps1).

param(
    [string]$Time = "18:30",     # local time; data sources are usually complete by early evening
    [string]$TaskName = "QuantDaily"
)

$root = Split-Path -Parent $PSScriptRoot
$script = Join-Path $root "scripts\run_daily.ps1"

# Full path on purpose: on this machine a bare "powershell.exe" is not resolvable by Task Scheduler
# (the task failed with 0x80070002, file not found).
$powershell = Join-Path $env:SystemRoot "System32\WindowsPowerShell\v1.0\powershell.exe"
$action = New-ScheduledTaskAction -Execute $powershell `
    -Argument "-NoProfile -ExecutionPolicy Bypass -File `"$script`"" -WorkingDirectory $root
$trigger = New-ScheduledTaskTrigger -Weekly -DaysOfWeek Monday, Tuesday, Wednesday, Thursday, Friday -At $Time
# StartWhenAvailable: if the PC was off at the scheduled time, run at the next opportunity.
# The job itself is safe to run late or twice: processed days are never recomputed.
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -DontStopIfGoingOnBatteries `
    -AllowStartIfOnBatteries -ExecutionTimeLimit (New-TimeSpan -Hours 1)

Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings `
    -Description "Quant daily job: update data, advance paper/live accounts, write reports" -Force | Out-Null

Write-Output "Registered task '$TaskName' at $Time on weekdays. Script: $script"
Write-Output "Holidays are handled by the job itself (non-trading days are skipped)."
