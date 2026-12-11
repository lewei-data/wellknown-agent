# 每日采集与指数发布。由计划任务调用，也可手动执行。
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $root

$var = Join-Path $root "var"
New-Item -ItemType Directory -Force -Path $var | Out-Null
$log = Join-Path $var "daily.log"
$stamp = Get-Date -Format "yyyy-MM-dd HH:mm:ss"

"=== $stamp start ===" | Out-File -Append -Encoding utf8 $log
python -m wkindex pipeline --cohort all --workers 48 --timeout 6 *>> $log
$code = $LASTEXITCODE
if ($code -ne 0) {
    "!!! pipeline exit $code" | Out-File -Append -Encoding utf8 $log
    exit $code
}

$status = python -m wkindex status *>> $log
$fresh = (python -m wkindex status) -join "`n"

if ((Get-Date).Day -eq 1) {
    $prev = (Get-Date).AddMonths(-1).ToString("yyyy-MM")
    python -m wkindex monthly --month $prev *>> $log
}

"=== $stamp done ===" | Out-File -Append -Encoding utf8 $log

if ($fresh -match "STALE") {
    "!!! freshness stale" | Out-File -Append -Encoding utf8 $log
    exit 2
}
exit 0
