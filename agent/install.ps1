# Print Far Home agent installer for Windows.
# Usage (PowerShell):  $env:PFH_SERVER="https://print.example.com"; $env:PFH_TOKEN="xxxx"; irm $env:PFH_SERVER/agent/install.ps1 | iex
# PFH_TOKEN co the de trong: installer se chay "pfh-agent pair" (ghep noi bang ma) truoc khi bat task.
$ErrorActionPreference = "Stop"
[Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
$sumatraVersion = "3.6.1"
$sumatraSha256_64 = "98b33a518d42986856d225064b0cd2d3643ecf78cbf84ab873d26cc51877a544"
$sumatraSha256_32 = "670e694a5c91633d28ab0df689b4dbf92021183cfe82270ae552cb617a0a07ed"
if (-not $env:PFH_SERVER) { throw "Thieu PFH_SERVER" }
$server = $env:PFH_SERVER.TrimEnd("/")

# http:// chi duoc phep khi duong truyen da xac thuc: loopback, Tailscale (100.64/10, fd7a:115c:a1e0::/48, *.ts.net).
# Noi khac (LAN thuong) can PFH_ALLOW_HTTP=1.
function Test-HttpTrusted($u) {
    try { $uri = [Uri]$u } catch { return $false }
    $h = $uri.Host.Trim("[", "]").TrimEnd(".").ToLower()
    if ($h -eq "localhost" -or $h.EndsWith(".localhost") -or $h.EndsWith(".ts.net")) { return $true }
    $ip = $null
    if (-not [System.Net.IPAddress]::TryParse(($h -replace "%.*$", ""), [ref]$ip)) { return $false }
    if ([System.Net.IPAddress]::IsLoopback($ip)) { return $true }
    $b = $ip.GetAddressBytes()
    if ($b.Length -eq 4) { return ($b[0] -eq 100 -and $b[1] -ge 64 -and $b[1] -le 127) }
    return ($b[0] -eq 0xfd -and $b[1] -eq 0x7a -and $b[2] -eq 0x11 -and $b[3] -eq 0x5c -and $b[4] -eq 0xa1 -and $b[5] -eq 0xe0)
}
if ($server -match "^https://") { }
elseif ($server -match "^http://") {
    if ($env:PFH_ALLOW_HTTP -ne "1" -and -not (Test-HttpTrusted $server)) {
        throw "PFH_SERVER dung http:// qua mang khong duoc xac thuc. Hay dung https://, dia chi Tailscale (100.x / *.ts.net) hoac localhost; neu chi dung trong LAN tin cay, dat PFH_ALLOW_HTTP=1."
    }
} else { throw "PFH_SERVER phai bat dau bang https:// (hoac http:// tren Tailscale/localhost)" }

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

# Only well-known locations, never a recursive search; every candidate must pass Test-Python.
function Find-Python {
    if ($env:PFH_PYTHON -and (Test-Path $env:PFH_PYTHON -PathType Leaf) -and (Test-Python $env:PFH_PYTHON)) { return $env:PFH_PYTHON }
    $py = Get-Command py -ErrorAction SilentlyContinue
    if ($py -and $py.Source -notmatch "WindowsApps") {
        try {
            $exe = (& $py.Source -3 -c "import sys; print(sys.executable)" 2>$null | Select-Object -First 1)
            if ($LASTEXITCODE -eq 0 -and $exe -and (Test-Path $exe) -and (Test-Python $exe)) { return $exe }
        } catch { }
    }
    $cmd = Get-Command python -ErrorAction SilentlyContinue
    if ($cmd -and $cmd.Source -notmatch "WindowsApps" -and (Test-Python $cmd.Source)) { return $cmd.Source }
    $globs = @()
    if ($env:LOCALAPPDATA) { $globs += (Join-Path $env:LOCALAPPDATA "Programs\Python\Python3*\python.exe") }
    if ($env:ProgramFiles) { $globs += (Join-Path $env:ProgramFiles "Python3*\python.exe") }
    foreach ($g in $globs) {
        foreach ($h in (Get-ChildItem -Path $g -ErrorAction SilentlyContinue | Sort-Object FullName -Descending)) {
            if (Test-Python $h.FullName) { return $h.FullName }
        }
    }
    return $null
}

# SumatraPDF.exe must be the real portable build: VersionInfo names SumatraPDF, is not the installer, and is not a stub.
# A bad copy (an installer renamed, a truncated file) exits 0 on -print-to and prints nothing.
function Test-SumatraExe($exe) {
    try {
        # SumatraPDF switches to installer mode when its file name contains "install" (the installer also has the app's version resource)
        if ([IO.Path]::GetFileName($exe).ToLower().Contains("install")) { return $false }
        $f = Get-Item -LiteralPath $exe -ErrorAction Stop
        $len = $f.Length
        try {  # a symlink reports its own tiny size: measure the target (LinkTarget on PS 7, Target on PS 5.1)
            $t = $f.LinkTarget
            if (-not $t) { $t = $f.Target }
            if ($t) {
                $tp = @($t)[0]
                if (-not [IO.Path]::IsPathRooted($tp)) { $tp = Join-Path $f.DirectoryName $tp }
                if (Test-Path -LiteralPath $tp -PathType Leaf) { $len = (Get-Item -LiteralPath $tp).Length }
            }
        } catch { }
        if ($len -lt 1MB) { return $false }
        $vi = $f.VersionInfo
        $name = "$($vi.ProductName) $($vi.FileDescription)"
        if ($name -notmatch "SumatraPDF") { return $false }
        if ("$($vi.FileDescription)" -match "install") { return $false }
        return $true
    } catch { return $false }
}

function Find-Sumatra {
    if ($env:PFH_SUMATRA -and (Test-Path $env:PFH_SUMATRA -PathType Leaf) -and ([IO.Path]::GetFileName($env:PFH_SUMATRA) -like "SumatraPDF*.exe")) {
        if (Test-SumatraExe $env:PFH_SUMATRA) { return $env:PFH_SUMATRA }
        Write-Warning "PFH_SUMATRA ($env:PFH_SUMATRA) khong phai SumatraPDF portable hop le - bo qua"
    }
    $c = @("$env:ProgramFiles\SumatraPDF\SumatraPDF.exe", "${env:ProgramFiles(x86)}\SumatraPDF\SumatraPDF.exe",
           "$env:LOCALAPPDATA\SumatraPDF\SumatraPDF.exe", "$env:LOCALAPPDATA\Microsoft\WinGet\Links\SumatraPDF.exe")
    $hit = $c | Where-Object { $_ -and (Test-Path $_) -and (Test-SumatraExe $_) } | Select-Object -First 1
    if ($hit) { return $hit }
    foreach ($bad in ($c | Where-Object { $_ -and (Test-Path $_) -and -not (Test-SumatraExe $_) })) {
        Write-Warning "Bo qua $bad (khong phai SumatraPDF portable hop le: bo cai dat hoac file hong)"
    }
    # PATH last: well-known install folders win over anything a user-writable PATH entry provides.
    $pathExe = Get-Command SumatraPDF.exe -ErrorAction SilentlyContinue
    if ($pathExe -and (Test-SumatraExe $pathExe.Source)) { return $pathExe.Source }
    $pk = Join-Path $env:LOCALAPPDATA "Microsoft\WinGet\Packages"
    if (Test-Path $pk) {
        $f = Get-ChildItem -Path $pk -Filter "SumatraPDF*.exe" -Recurse -Depth 3 -ErrorAction SilentlyContinue | Where-Object { Test-SumatraExe $_.FullName } | Select-Object -First 1
        if ($f) { return $f.FullName }
    }
    return $null
}

# winget returns non-zero when the package is already installed / nothing to upgrade: not an error.
$wingetOk = @(0, -1978335189, -1978335188, -1978335135)  # 0x8A15002B already installed; 0x8A15002C, 0x8A150061 no applicable upgrade
function Install-Winget($id) {
    if (-not (Get-Command winget -ErrorAction SilentlyContinue)) {
        if ($id -eq "SumatraPDF.SumatraPDF") {
            Install-SumatraPortable
            return
        }
        throw "winget khong co san. Hay cai Python 3.12 tu https://www.python.org/downloads/windows/ (chon Add python.exe to PATH) hoac dat PFH_PYTHON roi chay lai."
    }
    winget install -e --id $id --accept-package-agreements --accept-source-agreements
    $code = $LASTEXITCODE
    if ($code -ne 0 -and $wingetOk -notcontains $code) {
        Write-Warning "winget cai $id tra ve ma $code - van thu tim lai ban da cai"
    }
    Refresh-Path
}

function Install-SumatraPortable {
    $arch = if ([Environment]::Is64BitOperatingSystem) { "64" } else { "32" }
    $expected = if ($arch -eq "64") { $sumatraSha256_64 } else { $sumatraSha256_32 }
    # 64-bit: SumatraPDF-<v>-64.zip, 32-bit: SumatraPDF-<v>.zip; each holds a single SumatraPDF-<v>-<arch>.exe
    $name = if ($arch -eq "64") { "SumatraPDF-$sumatraVersion-64.zip" } else { "SumatraPDF-$sumatraVersion.zip" }
    $url = "https://www.sumatrapdfreader.org/dl/rel/$sumatraVersion/$name"
    $zip = Join-Path $env:TEMP "SumatraPDF-$sumatraVersion-$arch.zip"
    $tmp = Join-Path $env:TEMP ([Guid]::NewGuid().ToString())
    try {
        Invoke-WebRequest $url -OutFile $zip -UseBasicParsing
        $got = (Get-FileHash $zip -Algorithm SHA256).Hash.ToLower()
        if ($got -ne $expected) { Remove-Item $zip -ErrorAction SilentlyContinue; throw "SHA-256 SumatraPDF khong khop: $got" }
        Expand-Archive -Path $zip -DestinationPath $tmp -Force
        $exe = Get-ChildItem $tmp -Filter "SumatraPDF*.exe" -Recurse | Select-Object -First 1
        if (-not $exe) { throw "Goi SumatraPDF khong co SumatraPDF.exe" }
        $dest = Join-Path $env:LOCALAPPDATA "SumatraPDF"
        New-Item -ItemType Directory -Path $dest -Force | Out-Null
        Move-Item $exe.FullName (Join-Path $dest "SumatraPDF.exe") -Force
    } catch {
        throw ("Khong tai/giai nen duoc SumatraPDF: " + $_.Exception.Message + ". Hay tai SumatraPDF thu cong va chep SumatraPDF.exe vao %LOCALAPPDATA%\SumatraPDF, hoac dat PFH_SUMATRA=<duong dan SumatraPDF.exe> roi chay lai.")
    } finally {
        Remove-Item $zip,$tmp -Recurse -Force -ErrorAction SilentlyContinue
    }
}

Refresh-Path
$py = Find-Python
if (-not $py) {
    Write-Host "==> Cai Python 3.12 bang winget"
    Install-Winget "Python.Python.3.12"
    $py = Find-Python
    if (-not $py) { throw "Khong tim thay Python sau khi cai. Hay cai Python 3.12 tu https://www.python.org/downloads/windows/ (chon Add python.exe to PATH) hoac dat PFH_PYTHON roi chay lai." }
}

$sumatra = Find-Sumatra
if (-not $sumatra) {
    Write-Host "==> Cai SumatraPDF"
    Install-Winget "SumatraPDF.SumatraPDF"
    $sumatra = Find-Sumatra
    if (-not $sumatra) {
        # winget missing/failed, or only a bad copy (installer / broken exe) was found: take the SHA-pinned portable build
        Write-Host "==> Tai SumatraPDF portable $sumatraVersion (SHA-256 co dinh)"
        Install-SumatraPortable
        $sumatra = Find-Sumatra
    }
    if (-not $sumatra) { throw "Van khong tim thay SumatraPDF. Chep SumatraPDF.exe vao %LOCALAPPDATA%\SumatraPDF\ hoac dat `$env:PFH_SUMATRA='F:\path\SumatraPDF.exe'` roi chay lai." }
}

$dir = Join-Path $env:LOCALAPPDATA "pfh-agent"
# Stop the old agent BEFORE touching the venv: it holds Scripts\pythonw.exe and the .pyd files open.
$taskName = "PrintFarHome Agent"
# Stop the running agent (supervisor + worker, and the venv pythonw launcher processes) so the new one is the only one.
function Stop-OldAgent {
    Stop-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
    $venv = $dir.TrimEnd("\") + "\"
    $pids = @(Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object {
        $_.Name -match "^pythonw?\.exe$" -and $_.ProcessId -ne $PID -and (
            ($_.ExecutablePath -and $_.ExecutablePath.StartsWith($venv, [StringComparison]::OrdinalIgnoreCase)) -or
            ($_.CommandLine -and $_.CommandLine -like "*pfh_agent*" -and $_.CommandLine.IndexOf($dir, [StringComparison]::OrdinalIgnoreCase) -ge 0) -or
            ($_.CommandLine -and $_.CommandLine -match "\s-m\s+pfh_agent(\s|$)")) } |  # an orphan base interpreter
        ForEach-Object { $_.ProcessId })
    # the base interpreter started by a venv launcher lives outside the venv: take it by parent / command line too
    $all = @(Get-CimInstance Win32_Process -ErrorAction SilentlyContinue)
    $kids = @($all | Where-Object { $pids -contains $_.ParentProcessId -and $_.Name -match "^pythonw?\.exe$" } | ForEach-Object { $_.ProcessId })
    $all = @($pids + $kids | Select-Object -Unique)
    foreach ($id in $all) { Stop-Process -Id $id -Force -ErrorAction SilentlyContinue }
    $end = (Get-Date).AddSeconds(5)
    while ($all.Count -gt 0 -and (Get-Date) -lt $end -and @(Get-Process -Id $all -ErrorAction SilentlyContinue).Count -gt 0) { Start-Sleep -Milliseconds 250 }
}
Stop-OldAgent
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

$cfgPath = Join-Path $env:APPDATA "pfh-agent.json"
$token = $env:PFH_TOKEN
if (-not $token -and (Test-Path $cfgPath)) {
    # Chay lai khong kem token: giu token cu trong file cau hinh.
    try { $old = Get-Content -Raw -Path $cfgPath | ConvertFrom-Json; if ($old.token) { $token = [string]$old.token } } catch { }
}
$cfg = @{ server = $server; token = $(if ($token) { $token } else { "" }); only_brother = $true }
if ($sumatra) { $cfg.sumatra = $sumatra }
if ($env:PFH_ALLOW_HTTP -eq "1") { $cfg.allow_http = $true }
$cfg | ConvertTo-Json | Set-Content -Path $cfgPath -Encoding UTF8
# Chi nguoi dung hien tai, SYSTEM va Administrators duoc doc file chua token.
$me = "$env:USERDOMAIN\$env:USERNAME"
& icacls $cfgPath /inheritance:r /grant:r "${me}:(F)" "SYSTEM:(F)" "Administrators:(F)" 2>&1 | Out-Null
Write-Host "==> Ghi cau hinh: $cfgPath"

# Tu cap nhat: agent thoat ma 75 -> pfh_agent tu chay lai chinh no (vong lap trong __main__), con task restart-on-failure la lop du phong.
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

# Khong bao gio bat agent khi chua co token: ghep noi bang ma truoc.
if (-not $token) {
    Write-Host "==> Chua co token: ghep noi bang ma"
    $pfh = Join-Path $dir "Scripts\pfh-agent.exe"
    & $pfh pair --server $server --config $cfgPath --no-service
    if ($LASTEXITCODE -ne 0) {
        Disable-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue | Out-Null
        Write-Warning "Ghep noi chua thanh cong; agent CHUA duoc bat."
        Write-Host "Chay lai (PowerShell): & `"$pfh`" pair --config `"$cfgPath`""
        throw "Ghep noi that bai (ma $LASTEXITCODE)"
    }
}
Stop-OldAgent
Start-ScheduledTask -TaskName $taskName
Write-Host "==> Xong. Agent dang chay (task '$taskName')."
