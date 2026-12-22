# Print Far Home - native all-in-one installer (hub + built-in agent) for Windows 10/11.
# Run in an ELEVATED PowerShell from a repo checkout:
#   powershell -ExecutionPolicy Bypass -File packaging\windows\install.ps1 [-Listen 127.0.0.1|0.0.0.0] [-Port 8080]
#       [-PublicUrl https://...] [-NoOffice] [-OpenFirewall] [-RunAsCurrentUser] [-Uninstall [-Purge]]
# By default the hub runs as a dedicated, non-admin local account "pfh-svc" (random password kept only by Task Scheduler;
# rerunning the installer resets it). -RunAsCurrentUser runs it as the installing admin instead (less secure).
# (ASCII only on purpose: Windows PowerShell 5.1 reads BOM-less files as ANSI.)
param(
    [string]$Listen = "",
    [int]$Port = 0,
    [string]$PublicUrl = "",
    [switch]$NoOffice,
    [switch]$OpenFirewall,
    [switch]$RunAsCurrentUser,
    [switch]$Uninstall,
    [switch]$Purge
)
$ErrorActionPreference = "Stop"

$taskName = "PrintFarHome"
$fwName = "PrintFarHome"
$base = Join-Path $env:ProgramData "pfh"
$appDir = Join-Path $base "app"
$venv = Join-Path $appDir "venv"
$dataDir = Join-Path $base "data"
$logDir = Join-Path $base "logs"
$envFile = Join-Path $base "pfh.env"
$wrapper = Join-Path $base "run-hub.cmd"
$toolsDir = Join-Path $base "tools"
$svcName = "pfh-svc"

$isAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $isAdmin) { throw "Hay mo PowerShell bang 'Run as administrator' roi chay lai." }

function Stop-Hub {
    Stop-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
    # release file locks on the venv (hub + spawned agent)
    $procs = Get-CimInstance Win32_Process -ErrorAction SilentlyContinue |
        Where-Object { $_.ExecutablePath -and $_.ExecutablePath.StartsWith($venv, [StringComparison]::OrdinalIgnoreCase) }
    foreach ($p in $procs) { Stop-Process -Id $p.ProcessId -Force -ErrorAction SilentlyContinue }
    Start-Sleep -Seconds 1
}

if ($Uninstall) {
    Write-Host "==> Go Print Far Home"
    Stop-Hub
    Unregister-ScheduledTask -TaskName $taskName -Confirm:$false -ErrorAction SilentlyContinue
    if ($Purge -and (Get-LocalUser -Name $svcName -ErrorAction SilentlyContinue)) {
        Remove-LocalUser -Name $svcName -ErrorAction SilentlyContinue
        Write-Host "==> Da xoa tai khoan dich vu $svcName."
    }
    Get-NetFirewallRule -DisplayName $fwName -ErrorAction SilentlyContinue | Remove-NetFirewallRule -ErrorAction SilentlyContinue
    if ($Purge) {
        Remove-Item $base -Recurse -Force -ErrorAction SilentlyContinue
        Write-Host "==> Da xoa $base (gom cau hinh, du lieu, log)."
    } else {
        Remove-Item $appDir -Recurse -Force -ErrorAction SilentlyContinue
        Remove-Item $wrapper -Force -ErrorAction SilentlyContinue
        Write-Host "==> Giu lai cau hinh va du lieu trong $base (them -Purge de xoa)."
    }
    return
}

if ($Listen -ne "" -and $Listen -ne "127.0.0.1" -and $Listen -ne "0.0.0.0") { throw "-Listen chi nhan 127.0.0.1 hoac 0.0.0.0" }
if ($Port -ne 0 -and ($Port -lt 1 -or $Port -gt 65535)) { throw "-Port ngoai khoang 1-65535" }
if ($PublicUrl -ne "" -and $PublicUrl -notmatch '^https?://') { throw "-PublicUrl phai bat dau bang http:// hoac https://" }

$root = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
if (-not ((Test-Path (Join-Path $root "server\app")) -and (Test-Path (Join-Path $root "agent\pfh_agent")))) {
    throw "Hay chay script tu ban checkout cua repo (khong thay server\ va agent\ tai $root)."
}

$runUser = "$env:USERDOMAIN\$env:USERNAME"
if ($env:USERNAME -like '*$') { throw "Hay chay bang tai khoan nguoi dung thuong (khong phai SYSTEM)." }
if ($RunAsCurrentUser) { $runAccount = $runUser } else { $runAccount = "$env:COMPUTERNAME\$svcName" }

# 32-char random password (rejection sampling, guaranteed upper/lower/digit/symbol). Never stored by this script.
function New-ServicePassword {
    $chars = "ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789!@#%^*-_=+"
    $rng = New-Object System.Security.Cryptography.RNGCryptoServiceProvider
    try {
        $limit = 256 - (256 % $chars.Length)
        while ($true) {
            $sb = New-Object System.Text.StringBuilder
            $one = New-Object byte[] 1
            while ($sb.Length -lt 32) {
                $rng.GetBytes($one)
                if ($one[0] -lt $limit) { [void]$sb.Append($chars[$one[0] % $chars.Length]) }
            }
            $pw = $sb.ToString()
            if ($pw -cmatch '[A-Z]' -and $pw -cmatch '[a-z]' -and $pw -match '[0-9]' -and $pw -match '[!@#%^*_=+-]') { return $pw }
        }
    } finally { $rng.Dispose() }
}

# Create/refresh the local service account (Users only, no admin rights). Returns the fresh plaintext password.
function Initialize-ServiceAccount {
    $pw = New-ServicePassword
    $secure = ConvertTo-SecureString $pw -AsPlainText -Force
    if (-not (Get-LocalUser -Name $svcName -ErrorAction SilentlyContinue)) {
        New-LocalUser -Name $svcName -Password $secure -FullName "Print Far Home service" `
            -Description "Runs the Print Far Home hub (no interactive use)" `
            -PasswordNeverExpires -UserMayNotChangePassword -AccountNeverExpires | Out-Null
        Write-Host "==> Da tao tai khoan dich vu $svcName (khong phai admin)"
    } else {
        Set-LocalUser -Name $svcName -Password $secure -PasswordNeverExpires $true -UserMayChangePassword $false
        Enable-LocalUser -Name $svcName -ErrorAction SilentlyContinue
    }
    try { Add-LocalGroupMember -SID "S-1-5-32-545" -Member $svcName -ErrorAction Stop } catch { }
    foreach ($sid in @("S-1-5-32-544", "S-1-5-32-551", "S-1-5-32-580")) {
        try { Remove-LocalGroupMember -SID $sid -Member $svcName -ErrorAction Stop } catch { }
    }
    return $pw
}

function Refresh-Path {
    $env:Path = [Environment]::GetEnvironmentVariable("Path", "Machine") + ";" + [Environment]::GetEnvironmentVariable("Path", "User")
    $links = Join-Path $env:LOCALAPPDATA "Microsoft\WinGet\Links"
    if (Test-Path $links) { $env:Path += ";$links" }
}

function Test-Python($exe) {
    try {
        & $exe -c "import venv, ensurepip, sys; assert sys.version_info >= (3,9)" 2>$null
        return ($LASTEXITCODE -eq 0)
    } catch { return $false }
}

# True when $p (file or dir) lies under the installing user's profile (unreadable by the service account).
function Test-UnderUserProfile([string]$p) {
    if (-not $p) { return $true }
    try { $full = (Resolve-Path -LiteralPath $p -ErrorAction Stop).ProviderPath } catch { $full = $p }
    foreach ($root in @($env:USERPROFILE, $env:LOCALAPPDATA, $env:APPDATA)) {
        if (-not $root) { continue }
        $r = $root.TrimEnd('\') + '\'
        if (($full.TrimEnd('\') + '\').StartsWith($r, [StringComparison]::OrdinalIgnoreCase)) { return $true }
    }
    return $false
}

# Candidate acceptable? In machine-only mode the exe AND its base prefix must be outside every user profile.
function Test-Candidate($exe, [bool]$machineOnly) {
    if (-not (Test-Python $exe)) { return $false }
    if (-not $machineOnly) { return $true }
    if (Test-UnderUserProfile $exe) { return $false }
    try {
        $bp = (& $exe -c "import sys; print(sys.base_prefix)" 2>$null | Select-Object -First 1)
        if ($LASTEXITCODE -ne 0 -or -not $bp) { return $false }
        if (Test-UnderUserProfile $bp) { return $false }
    } catch { return $false }
    return $true
}

# Only well-known locations, never a recursive search; every candidate must pass Test-Candidate.
function Find-Python([bool]$machineOnly = $false) {
    $py = Get-Command py -ErrorAction SilentlyContinue
    if ($py -and $py.Source -notmatch "WindowsApps") {
        try {
            $exe = (& $py.Source -3 -c "import sys; print(sys.executable)" 2>$null | Select-Object -First 1)
            if ($LASTEXITCODE -eq 0 -and $exe -and (Test-Path $exe) -and (Test-Candidate $exe $machineOnly)) { return $exe }
        } catch { }
    }
    # Every interpreter registered with the py launcher (py -3 may prefer a per-user one)
    if ($py -and $py.Source -notmatch "WindowsApps") {
        try {
            $listed = & $py.Source -0p 2>$null
            if ($LASTEXITCODE -eq 0 -and $listed) {
                foreach ($line in $listed) {
                    if ($line -match '([A-Za-z]:\\.*python\.exe)\s*$') {
                        $cand = $Matches[1]
                        if ((Test-Path $cand) -and (Test-Candidate $cand $machineOnly)) { return $cand }
                    }
                }
            }
        } catch { }
    }
    $cmd = Get-Command python -ErrorAction SilentlyContinue
    if ($cmd -and $cmd.Source -notmatch "WindowsApps" -and (Test-Candidate $cmd.Source $machineOnly)) { return $cmd.Source }
    $globs = @()
    if ((-not $machineOnly) -and $env:LOCALAPPDATA) { $globs += (Join-Path $env:LOCALAPPDATA "Programs\Python\Python3*\python.exe") }
    if ($env:ProgramFiles) { $globs += (Join-Path $env:ProgramFiles "Python3*\python.exe") }
    if (${env:ProgramFiles(x86)}) { $globs += (Join-Path ${env:ProgramFiles(x86)} "Python3*\python.exe") }
    if ($env:SystemDrive) { $globs += (Join-Path ($env:SystemDrive + "\") "Python3*\python.exe") }
    foreach ($g in $globs) {
        foreach ($h in (Get-ChildItem -Path $g -ErrorAction SilentlyContinue | Sort-Object FullName -Descending)) {
            if (Test-Candidate $h.FullName $machineOnly) { return $h.FullName }
        }
    }
    return $null
}

function Find-Sumatra {
    $c = @("$env:ProgramFiles\SumatraPDF\SumatraPDF.exe", "${env:ProgramFiles(x86)}\SumatraPDF\SumatraPDF.exe",
           "$env:LOCALAPPDATA\SumatraPDF\SumatraPDF.exe", "$env:LOCALAPPDATA\Microsoft\WinGet\Links\SumatraPDF.exe")
    $hit = $c | Where-Object { $_ -and (Test-Path $_) } | Select-Object -First 1
    if ($hit) { return $hit }
    $pk = Join-Path $env:LOCALAPPDATA "Microsoft\WinGet\Packages"
    if (Test-Path $pk) {
        $f = Get-ChildItem -Path $pk -Filter "SumatraPDF*.exe" -Recurse -Depth 3 -ErrorAction SilentlyContinue | Select-Object -First 1
        if ($f) { return $f.FullName }
    }
    return $null
}

function Find-Soffice {
    $c = @("$env:ProgramFiles\LibreOffice\program\soffice.exe", "${env:ProgramFiles(x86)}\LibreOffice\program\soffice.exe")
    return ($c | Where-Object { $_ -and (Test-Path $_) } | Select-Object -First 1)
}

# winget returns non-zero when the package is already installed / nothing to upgrade: not an error.
$wingetOk = @(0, -1978335189, -1978335188, -1978335135)  # 0x8A15002B already installed; 0x8A15002C, 0x8A150061 no applicable upgrade
$script:wingetLast = 0
function Install-Winget($id, [string[]]$extra = @()) {
    if (-not (Get-Command winget -ErrorAction SilentlyContinue)) {
        throw "Khong co winget (App Installer). Cai '$id' thu cong roi chay lai."
    }
    winget install -e --id $id @extra --accept-package-agreements --accept-source-agreements
    $script:wingetLast = $LASTEXITCODE
    if ($script:wingetLast -ne 0 -and $wingetOk -notcontains $script:wingetLast) {
        Write-Warning "winget cai $id tra ve ma $($script:wingetLast) - van thu tim lai ban da cai"
    }
    Refresh-Path
}

function Invoke-Checked([string]$what, [scriptblock]$cmd) {
    & $cmd
    if ($LASTEXITCODE -ne 0) { throw "$what that bai (ma $LASTEXITCODE)" }
}

# ---------- prerequisites ----------
Refresh-Path
$machineOnly = (-not $RunAsCurrentUser)
$py = Find-Python $machineOnly
if (-not $py) {
    if ($machineOnly) {
        Write-Host "==> Cai Python 3.12 machine-wide bang winget (pfh-svc can Python doc duoc, khong nam trong profile user)"
        Install-Winget "Python.Python.3.12" @("--scope", "machine")
    } else {
        Write-Host "==> Cai Python 3.12 bang winget"
        Install-Winget "Python.Python.3.12"
    }
    $py = Find-Python $machineOnly
    if (-not $py) {
        if ($machineOnly) {
            throw ("Khong tim thay Python >= 3.9 cai cho toan may (ngoai profile nguoi dung; ma winget $($script:wingetLast)). " +
                "Tai Python tu python.org va cai voi tuy chon 'Install for all users' (vao Program Files), roi mo lai PowerShell va chay lai; " +
                "hoac dung -RunAsCurrentUser (kem an toan hon).")
        }
        throw "Khong tim thay Python >= 3.9 (co venv/ensurepip) sau khi cai (ma winget $($script:wingetLast)). Mo lai PowerShell va chay lai."
    }
}
Write-Host "==> Python: $py"

$sumatra = Find-Sumatra
if (-not $sumatra) {
    Write-Host "==> Cai SumatraPDF bang winget"
    Install-Winget "SumatraPDF.SumatraPDF"
    $sumatra = Find-Sumatra
    if (-not $sumatra) { throw "Van khong tim thay SumatraPDF sau khi cai (ma winget $($script:wingetLast)). Cai thu cong (https://www.sumatrapdfreader.org) roi chay lai." }
}

$soffice = Find-Soffice
if (-not $soffice -and -not $NoOffice) {
    Write-Host "==> Cai LibreOffice bang winget (co the mat vai phut)"
    Install-Winget "TheDocumentFoundation.LibreOffice"
    $soffice = Find-Soffice
    if (-not $soffice) { Write-Warning "Khong tim thay LibreOffice sau khi cai: chi in duoc PDF/anh/van ban." }
}

# ---------- web + agent package ----------
if (-not (Test-Path (Join-Path $root "web\dist\index.html"))) {
    if (-not (Get-Command npm -ErrorAction SilentlyContinue)) {
        Write-Host "==> Cai Node.js LTS bang winget (de build web)"
        Install-Winget "OpenJS.NodeJS.LTS"
    }
    if (-not (Get-Command npm -ErrorAction SilentlyContinue)) { throw "Khong co npm. Mo lai PowerShell, hoac build web tren may khac (scripts\build-dist.ps1) va copy web\dist." }
    Write-Host "==> Build web"
    Push-Location (Join-Path $root "web")
    try {
        Invoke-Checked "npm ci" { npm.cmd ci }
        Invoke-Checked "npm run build" { npm.cmd run build }
    } finally { Pop-Location }
}
if (-not (Test-Path (Join-Path $root "web\dist\index.html"))) { throw "web\dist\index.html khong ton tai sau khi build." }
if (-not (Test-Path (Join-Path $root "dist\agent\pfh_agent.tar.gz"))) {
    Write-Host "==> Dong goi agent"
    & (Join-Path $root "scripts\build-dist.ps1") -SkipWeb
}

# ---------- copy app ----------
Write-Host "==> Sao chep ung dung vao $appDir"
Stop-Hub
foreach ($d in @($base, $appDir, $dataDir, $logDir)) { New-Item -ItemType Directory -Force -Path $d | Out-Null }

# Service account first (ACLs below refer to it), then lock the base dir BEFORE anything is written into it:
# Administrators + SYSTEM full, run account read/execute only; Modify only on data + logs.
$svcPassword = ""
if (-not $RunAsCurrentUser) { $svcPassword = Initialize-ServiceAccount }
Invoke-Checked "icacls (base)" { icacls $base /inheritance:r /grant:r "*S-1-5-32-544:(OI)(CI)F" "*S-1-5-18:(OI)(CI)F" "${runAccount}:(OI)(CI)RX" | Out-Null }
Invoke-Checked "icacls (data)" { icacls $dataDir /grant "${runAccount}:(OI)(CI)M" | Out-Null }
Invoke-Checked "icacls (logs)" { icacls $logDir /grant "${runAccount}:(OI)(CI)M" | Out-Null }
if (-not $RunAsCurrentUser) {
    # profile-like dirs for the service account (LibreOffice / SumatraPDF write settings here)
    foreach ($d in @("tmp", "appdata", "localappdata")) { New-Item -ItemType Directory -Force -Path (Join-Path $dataDir $d) | Out-Null }
    # Per-user tool installs (winget often installs SumatraPDF under the admin's profile) are unreadable by pfh-svc:
    # copy the portable SumatraPDF.exe into the root-locked tools dir instead.
    if ($sumatra -and $env:USERPROFILE -and $sumatra.StartsWith($env:USERPROFILE, [StringComparison]::OrdinalIgnoreCase)) {
        New-Item -ItemType Directory -Force -Path $toolsDir | Out-Null
        Copy-Item -Path $sumatra -Destination (Join-Path $toolsDir "SumatraPDF.exe") -Force
        $sumatra = Join-Path $toolsDir "SumatraPDF.exe"
    }
    if ($soffice -and $env:USERPROFILE -and $soffice.StartsWith($env:USERPROFILE, [StringComparison]::OrdinalIgnoreCase)) {
        Write-Warning "LibreOffice nam trong profile cua $env:USERNAME ($soffice) - $svcName khong doc duoc. Cai ban machine-wide (Program Files)."
    }
}
foreach ($d in @("server", "agent", "web\dist", "dist\agent")) {
    $p = Join-Path $appDir $d
    if (Test-Path $p) { Remove-Item $p -Recurse -Force }
}
function Copy-Tree($src, $dst) {
    New-Item -ItemType Directory -Force -Path $dst | Out-Null
    robocopy $src $dst /E /XD tests __pycache__ .pytest_cache node_modules "*.egg-info" /XF "*.pyc" /NFL /NDL /NJH /NJS /NP | Out-Null
    if ($LASTEXITCODE -ge 8) { throw "robocopy that bai (ma $LASTEXITCODE)" }
}
Copy-Tree (Join-Path $root "server") (Join-Path $appDir "server")
Copy-Tree (Join-Path $root "agent") (Join-Path $appDir "agent")
Copy-Tree (Join-Path $root "web\dist") (Join-Path $appDir "web\dist")
Copy-Tree (Join-Path $root "dist\agent") (Join-Path $appDir "dist\agent")

Write-Host "==> Tao venv va cai thu vien Python"
$vpy = Join-Path $venv "Scripts\python.exe"
if (-not (Test-Path $vpy)) { Invoke-Checked "Tao venv" { & $py -m venv $venv } }
if (-not $RunAsCurrentUser) {
    # The venv redirects to its base interpreter: pfh-svc must be able to read it (not under a user profile).
    $cfg = Join-Path $venv "pyvenv.cfg"
    $homeLine = $null
    if (Test-Path $cfg) { $homeLine = Get-Content -Path $cfg | Where-Object { $_ -match '^\s*home\s*=' } | Select-Object -First 1 }
    if (-not $homeLine) { throw "Khong doc duoc 'home =' trong $cfg." }
    $venvHome = ($homeLine -replace '^\s*home\s*=\s*', '').Trim()
    if (Test-UnderUserProfile $venvHome) {
        throw "Venv tro toi Python trong profile nguoi dung ($venvHome) - $svcName khong doc duoc. Xoa $venv roi chay lai (se dung Python machine-wide), hoac dung -RunAsCurrentUser."
    }
}
Invoke-Checked "pip upgrade" { & $vpy -m pip install --quiet --upgrade pip }
Invoke-Checked "pip cai server requirements" { & $vpy -m pip install --quiet --upgrade -r (Join-Path $appDir "server\requirements.txt") }
Invoke-Checked "pip cai agent" { & $vpy -m pip install --quiet --upgrade (Join-Path $appDir "agent") pywin32 }
Invoke-Checked "pip cai lai agent" { & $vpy -m pip install --quiet --force-reinstall --no-deps (Join-Path $appDir "agent") }
Remove-Item (Join-Path $appDir "agent\build") -Recurse -Force -ErrorAction SilentlyContinue

# ---------- env file (idempotent) ----------
function New-RandomText([int]$bytes, [bool]$hex) {
    $b = New-Object byte[] $bytes
    $rng = New-Object System.Security.Cryptography.RNGCryptoServiceProvider
    $rng.GetBytes($b); $rng.Dispose()
    if ($hex) { return (($b | ForEach-Object { $_.ToString("x2") }) -join "") }
    return ([Convert]::ToBase64String($b)).TrimEnd("=").Replace("+", "-").Replace("/", "_")
}

if (-not (Test-Path $envFile)) { New-Item -ItemType File -Path $envFile | Out-Null }
# lock down BEFORE writing secrets: Administrators + the run account only
Invoke-Checked "icacls (env file)" { icacls $envFile /inheritance:r /grant:r "*S-1-5-32-544:(F)" "${runAccount}:(R)" | Out-Null }

$lines = New-Object System.Collections.ArrayList
foreach ($l in (Get-Content -Path $envFile -ErrorAction SilentlyContinue)) { [void]$lines.Add([string]$l) }
function Get-Env([string]$key) {
    $v = $null
    foreach ($l in $lines) { if ($l.StartsWith("$key=")) { $v = $l.Substring($key.Length + 1) } }
    return $v
}
function Set-Env([string]$key, [string]$val) {
    for ($i = $lines.Count - 1; $i -ge 0; $i--) { if ($lines[$i].StartsWith("$key=")) { $lines.RemoveAt($i) } }
    [void]$lines.Add("$key=$val")
}
function Default-Env([string]$key, [string]$val) { if (-not (Get-Env $key)) { Set-Env $key $val } }

$newPassword = ""
if (-not (Get-Env "APP_PASSWORD")) { $newPassword = New-RandomText 18 $false; Set-Env "APP_PASSWORD" $newPassword }
Default-Env "SECRET_KEY" (New-RandomText 32 $true)
Default-Env "HOST" "127.0.0.1"
Default-Env "PORT" "8080"
Default-Env "LOCAL_AGENT_MODE" "spawn"
Default-Env "ENABLE_LOCAL_AGENT" "true"
Default-Env "ADMIN_PORT" "8081"
Default-Env "TAILNET_BIND" "auto"
Default-Env "DATA_DIR" $dataDir
if ($Listen -ne "") { Set-Env "HOST" $Listen }
if ($Port -ne 0) { Set-Env "PORT" "$Port" }
if ($PublicUrl -ne "") { Set-Env "PUBLIC_URL" $PublicUrl }
# tool paths are re-discovered on every run
if ($soffice) { Set-Env "SOFFICE_PATH" $soffice }
if ($sumatra) { Set-Env "PFH_SUMATRA" $sumatra }
[IO.File]::WriteAllText($envFile, (($lines -join "`n") + "`n"), (New-Object System.Text.UTF8Encoding($false)))
$hostV = Get-Env "HOST"
$portV = [int](Get-Env "PORT")

# ---------- wrapper + scheduled task ----------
$profileEnv = ""
if (-not $RunAsCurrentUser) {
    $profileEnv = "set `"HOME=$dataDir`"`r`nset `"USERPROFILE=$dataDir`"`r`nset `"TEMP=$dataDir\tmp`"`r`nset `"TMP=$dataDir\tmp`"`r`nset `"APPDATA=$dataDir\appdata`"`r`nset `"LOCALAPPDATA=$dataDir\localappdata`""
}
$wrapperText = @"
@echo off
rem Print Far Home hub launcher (generated by packaging\windows\install.ps1)
set "PFH_ENV_FILE=$envFile"
$profileEnv
cd /d "$appDir\server"
if exist "$logDir\pfh.log" move /y "$logDir\pfh.log" "$logDir\pfh.log.1" >nul 2>&1
:loop
"$venv\Scripts\python.exe" -m app >> "$logDir\pfh.log" 2>&1
ping -n 6 127.0.0.1 >nul
goto loop
"@
[IO.File]::WriteAllText($wrapper, $wrapperText, (New-Object System.Text.UTF8Encoding($false)))

$action = New-ScheduledTaskAction -Execute "cmd.exe" -Argument "/c `"$wrapper`"" -WorkingDirectory $base
$settings = New-ScheduledTaskSettingsSet -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) `
    -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Seconds 0) `
    -StartWhenAvailable -MultipleInstances IgnoreNew
Unregister-ScheduledTask -TaskName $taskName -Confirm:$false -ErrorAction SilentlyContinue
if (-not $RunAsCurrentUser) {
    # Dedicated non-admin account; Task Scheduler stores the password (LogonType Password). Runs at startup, no logon needed.
    Register-ScheduledTask -TaskName $taskName -Action $action -Trigger (New-ScheduledTaskTrigger -AtStartup) -Settings $settings `
        -User $runAccount -Password $svcPassword -RunLevel Limited -Description "Print Far Home hub + agent" -ErrorAction Stop | Out-Null
    $svcPassword = ""
    Write-Host "==> Task '$taskName' chay luc khoi dong bang tai khoan $runAccount (khong phai admin)"
} else {
    # Less secure legacy mode: run as the installing admin, S4U (no stored password); at startup AND logon.
    # Limitation: S4U sessions cannot see per-user (network/connection) printers; local USB printers are fine.
    try {
        $triggers = @((New-ScheduledTaskTrigger -AtStartup), (New-ScheduledTaskTrigger -AtLogOn -User $runUser))
        $principal = New-ScheduledTaskPrincipal -UserId $runUser -LogonType S4U -RunLevel Limited
        Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $triggers -Settings $settings `
            -Principal $principal -Description "Print Far Home hub + agent" -ErrorAction Stop | Out-Null
        Write-Host "==> Task '$taskName' chay luc khoi dong + dang nhap (S4U, user $runUser) - CHE DO KEM AN TOAN HON"
    } catch {
        Write-Warning "Khong dang ky duoc task S4U/AtStartup ($($_.Exception.Message)) - chuyen sang chay khi dang nhap."
        Unregister-ScheduledTask -TaskName $taskName -Confirm:$false -ErrorAction SilentlyContinue
        Register-ScheduledTask -TaskName $taskName -Action $action -Trigger (New-ScheduledTaskTrigger -AtLogOn -User $runUser) `
            -Settings $settings -Description "Print Far Home hub + agent" | Out-Null
    }
}

# ---------- firewall ----------
Get-NetFirewallRule -DisplayName $fwName -ErrorAction SilentlyContinue | Remove-NetFirewallRule -ErrorAction SilentlyContinue
if ($OpenFirewall) {
    if ($hostV -eq "0.0.0.0") {
        New-NetFirewallRule -DisplayName $fwName -Direction Inbound -Action Allow -Protocol TCP -LocalPort $portV `
            -Profile Private,Domain | Out-Null
        Write-Host "==> Da mo firewall TCP $portV (chi profile Private/Domain)"
    } else {
        Write-Warning "-OpenFirewall bi bo qua vi hub chi nghe $hostV (dung -Listen 0.0.0.0 neu muon truy cap tu LAN)."
    }
}

Start-ScheduledTask -TaskName $taskName

# ---------- self-check ----------
Write-Host "==> Cho hub khoi dong (http://127.0.0.1:$portV/healthz)"
$ok = $false
for ($i = 0; $i -lt 60; $i++) {
    try {
        $r = Invoke-WebRequest -Uri "http://127.0.0.1:$portV/healthz" -UseBasicParsing -TimeoutSec 2
        if ($r.StatusCode -eq 200) { $ok = $true; break }
    } catch { }
    Start-Sleep -Seconds 1
}
if ($ok) { Write-Host "==> Hub dang chay." } else {
    Write-Host "[LOI] Hub khong phan hoi /healthz sau 60 giay." -ForegroundColor Red
    if (Test-Path "$logDir\pfh.log") {
        Write-Host "--- 30 dong cuoi cua $logDir\pfh.log ---"
        Get-Content "$logDir\pfh.log" -Tail 30
    } else { Write-Host "(chua co $logDir\pfh.log - wrapper co the chua chay)" }
    try {
        $ti = Get-ScheduledTaskInfo -TaskName $taskName -ErrorAction Stop
        Write-Host ("Task '$taskName' LastTaskResult = {0} (0x{1:X8})" -f $ti.LastTaskResult, ([uint32]$ti.LastTaskResult))
    } catch { Write-Host "(khong doc duoc Get-ScheduledTaskInfo: $($_.Exception.Message))" }
    Write-Host "Goi y: kiem tra $svcName co quyen 'Log on as a batch job' (secpol.msc > Local Policies > User Rights Assignment; GPO co the chan)"
    Write-Host "       va Python phai cai cho toan may (Program Files, 'Install for all users'), khong nam trong profile cua admin."
    exit 1
}

Write-Host ""
Write-Host "--- May in Brother (Get-Printer) ---"
try {
    $pr = @(Get-Printer -ErrorAction Stop | Where-Object { $_.DriverName -like '*Brother*' })
    if ($pr.Count -gt 0) { $pr | Format-Table Name, DriverName, PortName -AutoSize | Out-String | Write-Host }
    else { Write-Host "(chua co may in Brother; agent se huong dan/tu cai khi thay thiet bi)" }
} catch { Write-Host "(khong doc duoc danh sach may in: $($_.Exception.Message))" }
Write-Host "--- Thiet bi USB Brother (VID_04F9) ---"
try {
    $usb = @(Get-PnpDevice -PresentOnly -ErrorAction Stop | Where-Object { $_.InstanceId -like 'USB\VID_04F9*' })
    if ($usb.Count -gt 0) { $usb | Format-Table Status, FriendlyName, InstanceId -AutoSize | Out-String | Write-Host }
    else { Write-Host "(khong thay thiet bi Brother - kiem tra cap USB/nguon may in)" }
} catch { Write-Host "(khong doc duoc danh sach USB: $($_.Exception.Message))" }

if ($hostV -eq "0.0.0.0") {
    $ip = Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue |
        Where-Object { $_.IPAddress -notlike '127.*' -and $_.IPAddress -notlike '169.254.*' } | Select-Object -First 1 -ExpandProperty IPAddress
    if (-not $ip) { $ip = "<ip-may-nay>" }
} else { $ip = "127.0.0.1" }
$url = Get-Env "PUBLIC_URL"
if (-not $url) { $url = "http://${ip}:$portV" }
Write-Host ""
Write-Host "================================================"
Write-Host " Print Far Home da san sang: $url"
if ($newPassword) { Write-Host " Mat khau dang nhap (chi hien mot lan): $newPassword" }
else { Write-Host " Mat khau: giu nguyen nhu lan cai truoc (APP_PASSWORD trong $envFile)" }
Write-Host " Quan tri: http://127.0.0.1:$(Get-Env 'ADMIN_PORT') (chi tren may nay; hoac qua Tailscale: http://<ip-tailscale>:$portV)"
Write-Host " Meo: vao Cai dat > Mat khau chia se de dat mat khau cho nguoi khac vao trang tai file/in."
Write-Host " Cau hinh: $envFile   Log: $logDir\pfh.log"
Write-Host "================================================"
