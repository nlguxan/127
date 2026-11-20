#requires -Version 5.1
param([string]$PythonExe = "python")
$ErrorActionPreference = "Stop"
Set-Location -LiteralPath $PSScriptRoot
$bundle = Join-Path $PSScriptRoot ".offline"
$manifest = Join-Path $bundle "sha256.json"
if (-not (Test-Path -LiteralPath $manifest)) { throw "请从完整离线交付包安装。" }
$files = Get-Content -Raw -Encoding UTF8 -LiteralPath $manifest | ConvertFrom-Json
foreach ($entry in $files.PSObject.Properties) {
    $actual = (Get-FileHash -Algorithm SHA256 -LiteralPath (Join-Path $bundle $entry.Name)).Hash
    if ($actual -ne $entry.Value) { throw "安装介质校验失败 $($entry.Name)" }
}
$cmd = Get-Command $PythonExe -ErrorAction SilentlyContinue
$valid = $false
if ($cmd) {
    & $PythonExe -c "import sys,struct; sys.exit(0 if sys.version_info[:2]==(3,10) and struct.calcsize('P')==8 else 1)"
    $valid = $LASTEXITCODE -eq 0
}
if (-not $valid) {
    $installer = Join-Path $bundle "python-3.10.11-amd64.exe"
    $process = Start-Process -FilePath $installer -ArgumentList "/quiet","InstallAllUsers=0","Include_launcher=0","Include_test=0","PrependPath=0" -Wait -PassThru -WindowStyle Hidden
    if ($process.ExitCode -notin 0,3010) { throw "Python 安装失败 $($process.ExitCode)" }
    $PythonExe = Join-Path $env:LOCALAPPDATA "Programs/Python/Python310/python.exe"
}
& $PythonExe -m venv .venv
if ($LASTEXITCODE) { throw "创建 Python 环境失败" }
$runtime = Join-Path $PSScriptRoot ".venv/Scripts/python.exe"
& $runtime -m pip --disable-pip-version-check --isolated install --no-index --find-links (Join-Path $bundle "wheels") -r requirements.txt
if ($LASTEXITCODE) { throw "离线依赖安装失败" }
& $runtime -m review.maintenance ensure ".review-data/本机初始账号.txt"
if ($LASTEXITCODE) { throw "初始化失败" }
Write-Output "安装完成。运行 .\Start-Lab.ps1 启动系统。"
