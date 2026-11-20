#requires -Version 5.1
param([string]$BindAddress="127.0.0.1",[int]$Port=5127)
$ErrorActionPreference="Stop"
Set-Location -LiteralPath $PSScriptRoot
$env:BALANCE_HOST=$BindAddress
$env:BALANCE_PORT=$Port
Write-Output "电子天平校验服务 http://${BindAddress}:$Port"
& ".\.venv\Scripts\python.exe" -m review.app
exit $LASTEXITCODE
