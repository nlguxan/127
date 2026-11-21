#requires -Version 5.1
param([string]$BindAddress="127.0.0.1",[int]$Port=5127)
$ErrorActionPreference="Stop"
Set-Location -LiteralPath $PSScriptRoot
$env:BALANCE_HOST=$BindAddress
$env:BALANCE_PORT=$Port
$runtime = Join-Path $PSScriptRoot ".venv/Scripts/python.exe"
if (-not (Test-Path $runtime)) { throw "请先运行 Install-Offline.ps1。" }
& $runtime -c "import struct,sys; sys.exit(0 if sys.version_info[:2] == (3,12) and struct.calcsize('P') == 8 else 1)"
if ($LASTEXITCODE -ne 0) { throw "当前虚拟环境需要 Python 3.12 x64，请在新目录安装。" }
Write-Output "电子天平校验服务 http://${BindAddress}:$Port"
& $runtime -m review.app
exit $LASTEXITCODE
