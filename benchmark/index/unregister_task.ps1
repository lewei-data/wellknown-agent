# 卸载每日采集任务
Unregister-ScheduledTask -TaskName "wkindex-daily" -Confirm:$false -ErrorAction SilentlyContinue
Write-Output "wkindex-daily removed"
