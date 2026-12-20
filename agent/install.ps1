# Print Far Home agent installer for Windows.
# Usage (PowerShell):  $env:PFH_SERVER="https://print.example.com"; $env:PFH_TOKEN="xxxx"; irm $env:PFH_SERVER/agent/install.ps1 | iex
$ErrorActionPreference = "Stop"
if (-not $env:PFH_SERVER -or -not $env:PFH_TOKEN) { throw "Thieu PFH_SERVER / PFH_TOKEN" }
$server = $env:PFH_SERVER.TrimEnd("/")

function Find-Python {
    foreach ($c in @("py", "python")) {
        $cmd = Get-Command $c -ErrorAction SilentlyContinue
        if ($cmd -and $cmd.Source -notmatch "WindowsApps") { return $cmd.Source }
    }
    return $null
}

$py = Find-Python
if (-not $py) {
    Write-Host "==> Cai Python 3.12 bang winget"
    winget install -e --id Python.Python.3.12 --accept-package-agreements --accept-source-agreements
    $env:Path = [Environment]::GetEnvironmentVariable("Path", "Machine") + ";" + [Environment]::GetEnvironmentVariable("Path", "User")
    $py = Find-Python
    if (-not $py) { throw "Khong tim thay Python sau khi cai. Mo lai PowerShell va chay lai." }
}

$sumatra = @("$env:ProgramFiles\SumatraPDF\SumatraPDF.exe", "$env:LOCALAPPDATA\SumatraPDF\SumatraPDF.exe") | Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $sumatra) {
    Write-Host "==> Cai SumatraPDF bang winget"
    winget install -e --id SumatraPDF.SumatraPDF --accept-package-agreements --accept-source-agreements
    $sumatra = @("$env:ProgramFiles\SumatraPDF\SumatraPDF.exe", "$env:LOCALAPPDATA\SumatraPDF\SumatraPDF.exe") | Where-Object { Test-Path $_ } | Select-Object -First 1
}

$dir = Join-Path $env:LOCALAPPDATA "pfh-agent"
Write-Host "==> Tao venv: $dir"
& $py -m venv $dir
$vpy = Join-Path $dir "Scripts\python.exe"
& $vpy -m pip install --quiet --upgrade pip
& $vpy -m pip install --quiet --upgrade "$server/agent/pfh_agent.tar.gz" pywin32

$cfg = @{ server = $server; token = $env:PFH_TOKEN; only_brother = $true }
if ($sumatra) { $cfg.sumatra = $sumatra }
$cfgPath = Join-Path $env:APPDATA "pfh-agent.json"
$cfg | ConvertTo-Json | Set-Content -Path $cfgPath -Encoding UTF8
Write-Host "==> Ghi cau hinh: $cfgPath"

$taskName = "PrintFarHome Agent"
$vpyw = Join-Path $dir "Scripts\pythonw.exe"
$action = New-ScheduledTaskAction -Execute $vpyw -Argument "-m pfh_agent"
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$settings = New-ScheduledTaskSettingsSet -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) `
    -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Seconds 0) -StartWhenAvailable
Unregister-ScheduledTask -TaskName $taskName -Confirm:$false -ErrorAction SilentlyContinue
Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $trigger -Settings $settings `
    -Description "Print Far Home agent" | Out-Null
Start-ScheduledTask -TaskName $taskName
Write-Host "==> Xong. Agent dang chay (task '$taskName')."
