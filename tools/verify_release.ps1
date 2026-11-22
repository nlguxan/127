#requires -Version 5.1
param(
    [Parameter(Mandatory)][string]$Archive,
    [Parameter(Mandatory)][ValidatePattern('^[A-Fa-f0-9]{64}$')][string]$ExpectedSha256,
    [string]$PythonExe,
    [switch]$ForceInstaller,
    [int]$Port = 15134
)
$ErrorActionPreference = "Stop"
$package = (Resolve-Path -LiteralPath $Archive).Path
$installArgs = @{}
if ($PythonExe) {
    $python = (Get-Command $PythonExe -CommandType Application).Source
    & $python (Join-Path $PSScriptRoot "check_runtime.py")
    if ($LASTEXITCODE) { throw "复验解释器须为 CPython 3.12 AMD64" }
    $installArgs.PythonExe = $python
}
if ($ForceInstaller) { $installArgs.ForceInstaller = $true }
$hash = (Get-FileHash -Algorithm SHA256 -LiteralPath $package).Hash
if ($hash -ne $ExpectedSha256) { throw "ZIP SHA-256 与交付值不符" }
$dir = Join-Path ([IO.Path]::GetTempPath()) ("balance-release-" + [guid]::NewGuid().ToString("N"))
Write-Output "复验目录 $dir"
Write-Output ("ZIP SHA-256 " +  $hash)
Expand-Archive -LiteralPath $package -DestinationPath $dir
Push-Location $dir
$oldData = $env:BALANCE_DATA
$env:BALANCE_DATA = Join-Path $dir ".review-data"
try {
    # 模拟首次初始化在口令文件写入后、数据库提交前中断。
    New-Item -ItemType Directory -Force $env:BALANCE_DATA | Out-Null
    Set-Content -LiteralPath (Join-Path $env:BALANCE_DATA "本机初始账号.txt") -Value "中断演练"
    & .\Install-Offline.ps1 @installArgs
    if (-not (Get-ChildItem -LiteralPath $env:BALANCE_DATA -Filter "*.stale")) { throw "中断文件未保留" }
    $runtime = Join-Path $dir ".venv/Scripts/python.exe"
    & $runtime -X utf8 -m unittest discover -s tests -v
    if ($LASTEXITCODE) { throw "业务回归失败" }

    # 仅在本次临时目录模拟 venv 创建中断，验证重试保留数据。
    $credentials = Join-Path $env:BALANCE_DATA "本机初始账号.txt"
    $before = (Get-FileHash -LiteralPath $credentials).Hash
    $basePython = & $runtime -c "import sys; print(sys._base_executable)"
    Rename-Item -LiteralPath .venv -NewName ".venv-first"
    New-Item -ItemType Directory .venv | Out-Null
    New-Item -ItemType File .venv/.install-pending | Out-Null
    $blocked = $false
    try { & .\Start-Lab.ps1 -Port $Port } catch { $blocked = $_.Exception.Message -like "*安装尚未完成*" }
    if (-not $blocked) { throw "未完成安装应拒绝启动" }
    & .\Install-Offline.ps1 -PythonExe $basePython
    if ((Test-Path .venv/.install-pending) -or (Get-FileHash -LiteralPath $credentials).Hash -ne $before) {
        throw "重试未完成或已有账号文件发生变化"
    }
    $job = Start-Job -ArgumentList $dir,$Port -ScriptBlock {
        param($folder,$number)
        Set-Location -LiteralPath $folder
        & .\Start-Lab.ps1 -Port $number
    }
    try {
        $ready = $false
        foreach ($attempt in 1..40) {
            if ($job.State -ne "Running") { break }
            try {
                $page = Invoke-WebRequest "http://127.0.0.1:$Port/login" -UseBasicParsing -TimeoutSec 2
                if ($page.StatusCode -eq 200 -and $page.Content.Contains('name="password"')) { $ready = $true; break }
            } catch { Start-Sleep -Milliseconds 500 }
        }
        if (-not $ready) { Receive-Job $job; throw "启动或登录页检查失败" }
    } finally {
        Stop-Job $job
        Remove-Job $job
    }
} finally {
    $env:BALANCE_DATA = $oldData
    Pop-Location
}
Write-Output "干净安装、业务回归、中断重试和服务启动均通过。"
