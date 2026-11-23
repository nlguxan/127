#requires -Version 5.1
param([string]$PythonExe = "python", [switch]$ForceInstaller)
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
function Test-LabPython([string]$Exe) {
    if (-not $Exe -or -not (Get-Command $Exe -ErrorAction SilentlyContinue)) { return $false }
    & $Exe (Join-Path $PSScriptRoot "tools/check_runtime.py")
    return $LASTEXITCODE -eq 0
}
function Find-LabPython {
    foreach ($registry in 'HKCU:', 'HKLM:') {
        $key = Get-Item "$registry\Software\Python\PythonCore\3.12\InstallPath" -ErrorAction SilentlyContinue
        if ($key) {
            $candidate = $key.GetValue('ExecutablePath')
            if (-not $candidate -and $key.GetValue('')) {
                $candidate = Join-Path $key.GetValue('') 'python.exe'
            }
            if (Test-LabPython $candidate) { return $candidate }
        }
    }
}
$runtime = Join-Path $PSScriptRoot ".venv/Scripts/python.exe"
$pending = Join-Path $PSScriptRoot ".install-pending"
$legacyPending = Join-Path $PSScriptRoot ".venv/.install-pending"
if ((Test-Path .venv) -and -not (Test-Path $pending) -and -not (Test-Path $legacyPending)) {
    if (-not (Test-Path $runtime)) {
        throw "已有 .venv 缺少解释器。请将其移到备份目录后重试。"
    }
    if (-not (Test-LabPython $runtime)) {
        throw "已有虚拟环境与 Python 3.12 x64 不兼容。请在新目录安装并从备份验证。"
    }
}
$retry = (Test-Path $pending) -or (Test-Path $legacyPending)
New-Item -ItemType File -Path $pending -Force | Out-Null
if (-not (Test-Path $runtime) -or $retry -or $ForceInstaller) {
    if (-not (Test-LabPython $PythonExe)) { $PythonExe = Find-LabPython }
    if (-not $PythonExe -or $ForceInstaller) {
        $installer = Join-Path $bundle "python-3.12.10-amd64.exe"
        $process = Start-Process -FilePath $installer -ArgumentList "/quiet","InstallAllUsers=0","Include_launcher=0","Include_test=0","PrependPath=0" -Wait -PassThru -WindowStyle Hidden
        if ($process.ExitCode -notin 0,3010) { throw "Python 安装失败 $($process.ExitCode)" }
        $PythonExe = Find-LabPython
        if (-not $PythonExe) { $PythonExe = Join-Path $env:LOCALAPPDATA "Programs/Python/Python312/python.exe" }
        if (-not (Test-LabPython $PythonExe)) {
            throw "请使用 -PythonExe 指定已安装的 Python 3.12 x64 解释器。"
        }
    }
    New-Item -ItemType Directory -Path .venv -Force | Out-Null
    & $PythonExe -m venv .venv
    if ($LASTEXITCODE -ne 0) { throw "创建 Python 环境失败，可在解决原因后重新运行安装。" }
}
& $runtime -m pip --disable-pip-version-check --isolated install --no-index --find-links (Join-Path $bundle "wheels") -r requirements.txt
if ($LASTEXITCODE) { throw "离线依赖安装失败" }
& $runtime -m pip --disable-pip-version-check --isolated check
if ($LASTEXITCODE) { throw "依赖自检失败，请核对离线介质后重试。" }
$data = if ($env:BALANCE_DATA) { $env:BALANCE_DATA } else { Join-Path $PSScriptRoot ".review-data" }
& $runtime -c "from review.reports import register_font; register_font()"
if ($LASTEXITCODE) { throw "离线中文字体无法加载，请核对交付包或 BALANCE_FONT。" }
& $runtime -m review.maintenance ensure (Join-Path $data "本机初始账号.txt")
if ($LASTEXITCODE) { throw "初始化失败" }
if (Test-Path $legacyPending) { Remove-Item -LiteralPath $legacyPending }
Remove-Item -LiteralPath $pending
Write-Output "安装完成。运行 .\Start-Lab.ps1 启动系统。"
