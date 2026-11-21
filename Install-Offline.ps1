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
function Test-LabPython([string]$Exe) {
    if (-not $Exe -or -not (Get-Command $Exe -ErrorAction SilentlyContinue)) { return $false }
    & $Exe -c "import struct,sys; sys.exit(0 if sys.version_info[:2] == (3,12) and struct.calcsize('P') == 8 else 1)"
    return $LASTEXITCODE -eq 0
}
$runtime = Join-Path $PSScriptRoot ".venv/Scripts/python.exe"
if ((Test-Path .venv) -and -not (Test-LabPython $runtime)) {
    throw "已有虚拟环境与 Python 3.12 x64 不兼容。请在新目录安装并从备份验证。"
}
if (-not (Test-Path $runtime)) {
    if (-not (Test-LabPython $PythonExe)) {
        foreach ($registry in 'HKCU:', 'HKLM:') {
            $key = Get-Item "$registry\Software\Python\PythonCore\3.12\InstallPath" -ErrorAction SilentlyContinue
            if ($key) {
                $candidate = $key.GetValue('ExecutablePath')
                if (Test-LabPython $candidate) { $PythonExe = $candidate; break }
            }
        }
    }
    if (-not (Test-LabPython $PythonExe)) {
        $installer = Join-Path $bundle "python-3.12.10-amd64.exe"
        $process = Start-Process -FilePath $installer -ArgumentList "/quiet","InstallAllUsers=0","Include_launcher=0","Include_test=0","PrependPath=0" -Wait -PassThru -WindowStyle Hidden
        if ($process.ExitCode -notin 0,3010) { throw "Python 安装失败 $($process.ExitCode)" }
        $PythonExe = Join-Path $env:LOCALAPPDATA "Programs/Python/Python312/python.exe"
        if (-not (Test-LabPython $PythonExe)) {
            throw "请使用 -PythonExe 指定已安装的 Python 3.12 x64 解释器。"
        }
    }
    & $PythonExe -m venv .venv
    if ($LASTEXITCODE -ne 0) { throw "创建 Python 环境失败" }
}
& $runtime -m pip --disable-pip-version-check --isolated install --no-index --find-links (Join-Path $bundle "wheels") -r requirements.txt
if ($LASTEXITCODE) { throw "离线依赖安装失败" }
& $runtime -m review.maintenance ensure ".review-data/本机初始账号.txt"
if ($LASTEXITCODE) { throw "初始化失败" }
Write-Output "安装完成。运行 .\Start-Lab.ps1 启动系统。"
