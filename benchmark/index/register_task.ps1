# 注册每日 03:10 的采集任务（当前用户，仅登录时运行；生产请用 deploy/ 下的 systemd）
$ErrorActionPreference = "Stop"
$taskName = "wkindex-daily"
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$pwsh = (Get-Command pwsh -ErrorAction SilentlyContinue).Source
if (-not $pwsh) { $pwsh = (Get-Command powershell).Source }

$action = New-ScheduledTaskAction -Execute $pwsh `
    -Argument "-NoProfile -ExecutionPolicy Bypass -File `"$root\run_daily.ps1`"" `
    -WorkingDirectory $root
$trigger = New-ScheduledTaskTrigger -Daily -At 03:10
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable `
    -DontStopOnIdleEnd -MultipleInstances IgnoreNew `
    -ExecutionTimeLimit (New-TimeSpan -Hours 4)

Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $trigger `
    -Settings $settings -RunLevel Limited -Force `
    -Description "wkindex: 每日扫描 GEO/AEO/A2A 站点并更新三层指数" | Out-Null

Get-ScheduledTask -TaskName $taskName | Select-Object TaskName, State
