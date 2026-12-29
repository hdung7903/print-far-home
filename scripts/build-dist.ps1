# Build web\dist and dist\agent\ (pfh_agent.tar.gz + install scripts). PowerShell 5.1+.
# Usage: scripts\build-dist.ps1 [-SkipWeb]
param([switch]$SkipWeb)
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot

if (-not $SkipWeb) {
    if (-not (Get-Command npm -ErrorAction SilentlyContinue)) { throw "Can npm (Node.js >= 18) de build web" }
    Write-Host "==> Build web"
    Push-Location (Join-Path $root "web")
    try {
        npm ci --ignore-scripts
        if ($LASTEXITCODE -ne 0) { throw "npm ci that bai (ma $LASTEXITCODE)" }
        npm run build
        if ($LASTEXITCODE -ne 0) { throw "npm run build that bai (ma $LASTEXITCODE)" }
    } finally { Pop-Location }
}

Write-Host "==> Dong goi agent"
$out = Join-Path $root "dist\agent"
if (Test-Path $out) { Remove-Item $out -Recurse -Force }
New-Item -ItemType Directory -Path $out | Out-Null
$stage = Join-Path ([IO.Path]::GetTempPath()) ("pfh-build-" + [guid]::NewGuid().ToString("N"))
$dst = Join-Path $stage "pfh-agent"
New-Item -ItemType Directory -Path $dst | Out-Null
try {
    $src = Join-Path $root "agent"
    # robocopy exit codes 0-7 are success
    robocopy $src $dst /E /XD tests __pycache__ .pytest_cache "*.egg-info" (Join-Path $src "build") /XF "*.pyc" /NFL /NDL /NJH /NJS /NP | Out-Null
    if ($LASTEXITCODE -ge 8) { throw "robocopy that bai (ma $LASTEXITCODE)" }
    $tar = Join-Path $out "pfh_agent.tar.gz"
    tar -czf $tar -C $stage pfh-agent   # bsdtar ships with Windows 10 1803+
    if ($LASTEXITCODE -ne 0) { throw "tar that bai (ma $LASTEXITCODE)" }
} finally { Remove-Item $stage -Recurse -Force -ErrorAction SilentlyContinue }
# wheel for self-update (installed with --no-deps --no-index)
$tmpw = Join-Path ([IO.Path]::GetTempPath()) ("pfh-wheel-" + [guid]::NewGuid().ToString("N"))
Copy-Item $src $tmpw -Recurse
try { & python -m pip wheel --no-deps -q -w $out $tmpw; if ($LASTEXITCODE -ne 0) { Write-Host "!! Khong build duoc wheel: agent se khong tu cap nhat duoc" } }
finally { Remove-Item $tmpw -Recurse -Force -ErrorAction SilentlyContinue }
Copy-Item (Join-Path $src "install.sh"), (Join-Path $src "install.ps1") $out
$ver = [regex]::Match((Get-Content (Join-Path $src "pfh_agent\__init__.py") -Raw), '__version__ = "([^"]+)"').Groups[1].Value
[IO.File]::WriteAllText((Join-Path $out "VERSION"), $ver + "`n")
$h = (Get-FileHash (Join-Path $out "pfh_agent.tar.gz") -Algorithm SHA256).Hash.ToLower()
Write-Host "==> Xong: $out\pfh_agent.tar.gz (sha256 $h)"
