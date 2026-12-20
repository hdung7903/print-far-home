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
    if ($LASTEXITCODE -ne 0) { throw "winget cai Python that bai (ma $LASTEXITCODE)" }
    $env:Path = [Environment]::GetEnvironmentVariable("Path", "Machine") + ";" + [Environment]::GetEnvironmentVariable("Path", "User")
    $py = Find-Python
    if (-not $py) { throw "Khong tim thay Python sau khi cai. Mo lai PowerShell va chay lai." }
}

$sumatra = @("$env:ProgramFiles\SumatraPDF\SumatraPDF.exe", "$env:LOCALAPPDATA\SumatraPDF\SumatraPDF.exe") | Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $sumatra) {
    Write-Host "==> Cai SumatraPDF bang winget"
    winget install -e --id SumatraPDF.SumatraPDF --accept-package-agreements --accept-source-agreements
    if ($LASTEXITCODE -ne 0) { throw "winget cai SumatraPDF that bai (ma $LASTEXITCODE)" }
    $sumatra = @("$env:ProgramFiles\SumatraPDF\SumatraPDF.exe", "$env:LOCALAPPDATA\SumatraPDF\SumatraPDF.exe") | Where-Object { Test-Path $_ } | Select-Object -First 1
    if (-not $sumatra) { throw "Van khong tim thay SumatraPDF sau khi cai. Hay cai thu cong (https://www.sumatrapdfreader.org) roi chay lai." }
}

$dir = Join-Path $env:LOCALAPPDATA "pfh-agent"
Write-Host "==> Tao venv: $dir"
& $py -m venv $dir
if ($LASTEXITCODE -ne 0) { throw "Tao venv that bai (ma $LASTEXITCODE)" }
$vpy = Join-Path $dir "Scripts\python.exe"
& $vpy -m pip install --quiet --upgrade pip
if ($LASTEXITCODE -ne 0) { throw "pip upgrade that bai (ma $LASTEXITCODE)" }
$pkg = Join-Path $env:TEMP "pfh_agent.tar.gz"
Invoke-WebRequest "$server/agent/pfh_agent.tar.gz" -OutFile $pkg -UseBasicParsing
if ($env:PFH_SHA256) {
    $got = (Get-FileHash $pkg -Algorithm SHA256).Hash.ToLower()
    if ($got -ne $env:PFH_SHA256.ToLower()) { Remove-Item $pkg; throw "SHA-256 cua goi agent khong khop (co the bi gia mao): $got" }
    Write-Host "==> Da kiem tra SHA-256 goi agent"
} elseif ($env:PFH_ALLOW_UNVERIFIED -ne "1") {
    throw "Thieu PFH_SHA256 - hay copy lai lenh cai tu giao dien web"
}
& $vpy -m pip install --quiet --upgrade $pkg pywin32
if ($LASTEXITCODE -ne 0) { Remove-Item $pkg -ErrorAction SilentlyContinue; throw "pip cai agent that bai (ma $LASTEXITCODE)" }
Remove-Item $pkg -ErrorAction SilentlyContinue

$cfg = @{ server = $server; token = $env:PFH_TOKEN; only_brother = $true }
if ($sumatra) { $cfg.sumatra = $sumatra }
$cfgPath = Join-Path $env:APPDATA "pfh-agent.json"
$cfg | ConvertTo-Json | Set-Content -Path $cfgPath -Encoding UTF8
Write-Host "==> Ghi cau hinh: $cfgPath"

$taskName = "PrintFarHome Agent"
$vpyw = Join-Path $dir "Scripts\pythonw.exe"
$action = New-ScheduledTaskAction -Execute $vpyw -Argument "-m pfh_agent --config `"$cfgPath`""
$settings = New-ScheduledTaskSettingsSet -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) `
    -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Seconds 0) -StartWhenAvailable
$user = "$env:USERDOMAIN\$env:USERNAME"
Unregister-ScheduledTask -TaskName $taskName -Confirm:$false -ErrorAction SilentlyContinue
# Preferred: run at startup AND logon as the current user without needing an interactive session (S4U).
# Limitation: S4U sessions cannot see per-user (network/connection) printers; local USB printers are fine.
try {
    $triggers = @((New-ScheduledTaskTrigger -AtStartup), (New-ScheduledTaskTrigger -AtLogOn -User $user))
    $principal = New-ScheduledTaskPrincipal -UserId $user -LogonType S4U -RunLevel Limited
    Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $triggers -Settings $settings `
        -Principal $principal -Description "Print Far Home agent" -ErrorAction Stop | Out-Null
    Write-Host "==> Task chay luc khoi dong + dang nhap (S4U)"
} catch {
    Write-Warning "Khong dang ky duoc task S4U/AtStartup ($($_.Exception.Message)) - chuyen sang chay khi dang nhap (can mo PowerShell bang quyen Administrator de bat che do chay khi khoi dong)."
    Unregister-ScheduledTask -TaskName $taskName -Confirm:$false -ErrorAction SilentlyContinue
    Register-ScheduledTask -TaskName $taskName -Action $action -Trigger (New-ScheduledTaskTrigger -AtLogOn -User $user) `
        -Settings $settings -Description "Print Far Home agent" | Out-Null
}
Start-ScheduledTask -TaskName $taskName
Write-Host "==> Xong. Agent dang chay (task '$taskName')."
