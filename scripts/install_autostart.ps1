# Make the bot start by itself on this Windows computer: at sign-in, and again every 5 minutes if it stopped.
#   powershell -ExecutionPolicy Bypass -File scripts/install_autostart.ps1
# Remove it with:  Unregister-ScheduledTask -TaskName "CareerAutopilotBot" -Confirm:$false
param([string]$Python = "C:\Users\jayag\venvs\pingfarm\Scripts\pythonw.exe")
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
if (-not (Test-Path $Python)) { $Python = (Get-Command pythonw.exe).Source }

$action = New-ScheduledTaskAction -Execute $Python -Argument "`"$root\scripts\run_background.py`"" -WorkingDirectory $root
$atLogon = New-ScheduledTaskTrigger -AtLogOn -User "$env:USERDOMAIN\$env:USERNAME"
$repeat = New-ScheduledTaskTrigger -Once -At (Get-Date) -RepetitionInterval (New-TimeSpan -Minutes 5)
$settings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable -ExecutionTimeLimit (New-TimeSpan -Seconds 0)
Register-ScheduledTask -TaskName "CareerAutopilotBot" -Action $action -Trigger $atLogon, $repeat -Settings $settings -Description "Keeps the Career Autopilot Telegram bot running" -Force | Out-Null
Write-Host "Installed. The bot now starts at sign-in and restarts within 5 minutes if it stops."
