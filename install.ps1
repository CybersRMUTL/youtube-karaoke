# YouTube Karaoke: install (or update) on Windows 10 / 11 with one command in PowerShell:
#
#   irm https://raw.githubusercontent.com/CybersRMUTL/youtube-karaoke/main/install.ps1 | iex
#
# What it does, each step skipped when already done:
#   1. installs Git, Python 3.13, FFmpeg and Node.js with winget
#   2. downloads the project to %USERPROFILE%\youtube-karaoke ($env:KARAOKE_DIR to choose),
#      or updates it
#   3. makes its Python environment (.venv) and installs the libraries; Nvidia GPU found ->
#      requirements-nvidia.txt
#   4. puts the `karaoke` command in %LOCALAPPDATA%\Programs\karaoke and adds it to your PATH
# Run it again any time to update.

& {
$ErrorActionPreference = "Stop"
try {

$RepoUrl = if ($env:KARAOKE_REPO) { $env:KARAOKE_REPO } else { "https://github.com/CybersRMUTL/youtube-karaoke.git" }
$Dir = if ($env:KARAOKE_DIR) { $env:KARAOKE_DIR } else { Join-Path $env:USERPROFILE "youtube-karaoke" }
$Bin = Join-Path $env:LOCALAPPDATA "Programs\karaoke"

function Say($msg) { Write-Host "`n==> $msg" -ForegroundColor Magenta }
function Die($msg) { Write-Host "`nติดตั้งไม่สำเร็จ: $msg" -ForegroundColor Red; throw "karaoke install failed" }
function Have($cmd) { [bool](Get-Command $cmd -ErrorAction SilentlyContinue) }

# Programs installed a moment ago are on PATH only in new windows: read it again here.
function Refresh-Path {
    $machine = [Environment]::GetEnvironmentVariable("Path", "Machine")
    $user = [Environment]::GetEnvironmentVariable("Path", "User")
    $env:Path = "$machine;$user"
}

# A Python 3.11 or newer (not the Microsoft Store placeholder, which only opens the Store).
# Also looks where the python.org installer puts it, which is not always on PATH yet.
function Test-Python($exe, [string[]]$pyArgs) {
    try {
        $path = & $exe @pyArgs -c "import sys; print(sys.executable if sys.version_info >= (3, 11) else '')" 2>$null
        if ($LASTEXITCODE -eq 0 -and $path -and (Test-Path $path.Trim())) { return $path.Trim() }
    } catch { }
    return $null
}

function Find-Python {
    if (Have "py") {
        foreach ($v in "-3.13", "-3.12", "-3.11") {
            $p = Test-Python "py" @($v)
            if ($p) { return $p }
        }
    }
    if (Have "python") {
        $p = Test-Python "python" @()
        if ($p) { return $p }
    }
    foreach ($v in "313", "312", "311") {
        foreach ($exe in (Join-Path $env:LOCALAPPDATA "Programs\Python\Python$v\python.exe"),
                         (Join-Path $env:ProgramFiles "Python$v\python.exe")) {
            if (Test-Path $exe) {
                $p = Test-Python $exe @()
                if ($p) { return $p }
            }
        }
    }
    return $null
}

# Install with winget, then check with $found. Windows runs one installer at a time: if
# another one is busy (Windows Update, a program installing: error 1618), wait and try again.
function Winget-Install($id, $name, [scriptblock]$found) {
    Say "ติดตั้ง $name"
    for ($try = 1; $try -le 6; $try++) {
        winget install --id $id -e --accept-source-agreements --accept-package-agreements --silent |
            Tee-Object -Variable out | Out-Host
        $code = $LASTEXITCODE
        Refresh-Path
        if (& $found) { return }
        if (($out | Out-String) -notmatch "1618|Another installation") {
            Die "ติดตั้ง $name ไม่ได้ (winget รหัส $code) ลองติดตั้งเองด้วย: winget install --id $id -e"
        }
        if ($try -lt 6) {
            Write-Host "  Windows กำลังติดตั้งโปรแกรมอื่นอยู่ (เช่น Windows Update) รอ 30 วินาทีแล้วลองใหม่ ($try/5)" -ForegroundColor Yellow
            Start-Sleep -Seconds 30
        }
    }
    Die "ติดตั้ง $name ไม่ได้ เพราะ Windows ยังติดตั้งโปรแกรมอื่นค้างอยู่ รอให้ Windows Update ทำงานเสร็จ หรือรีสตาร์ทเครื่อง แล้วสั่งติดตั้งอีกครั้ง"
}

if (-not (Have "winget")) {
    Die "ไม่พบ winget เปิด Microsoft Store ติดตั้ง 'App Installer' แล้วสั่งอีกครั้ง"
}
if (-not (Have "git")) { Winget-Install "Git.Git" "Git" { Have "git" } }
if (-not (Find-Python)) { Winget-Install "Python.Python.3.13" "Python 3.13" { [bool](Find-Python) } }
if (-not (Have "ffmpeg")) { Winget-Install "Gyan.FFmpeg" "FFmpeg" { Have "ffmpeg" } }
if (-not (Have "node")) { Winget-Install "OpenJS.NodeJS.LTS" "Node.js" { Have "node" } }

$Py = Find-Python
if (-not $Py) { Die "ไม่พบ Python 3.11 ขึ้นไป ปิดแล้วเปิด PowerShell ใหม่ แล้วสั่งอีกครั้ง" }
if (-not (Have "git")) { Die "ไม่พบ Git ปิดแล้วเปิด PowerShell ใหม่ แล้วสั่งอีกครั้ง" }
if (-not (Have "ffmpeg")) { Die "ไม่พบ FFmpeg ปิดแล้วเปิด PowerShell ใหม่ แล้วสั่งอีกครั้ง" }
if (-not (Have "node")) { Die "ไม่พบ Node.js ปิดแล้วเปิด PowerShell ใหม่ แล้วสั่งอีกครั้ง" }

if (Test-Path (Join-Path $Dir ".git")) {
    Say "อัปเดตโปรเจกต์ใน $Dir"
    git -C $Dir pull --ff-only
    if ($LASTEXITCODE -ne 0) { Die "อัปเดตไม่ได้ ในโฟลเดอร์มีไฟล์ที่แก้ไว้ (ดูด้วย git -C `"$Dir`" status)" }
} elseif (Test-Path $Dir) {
    Die "$Dir มีอยู่แล้วแต่ไม่ใช่โปรเจกต์นี้ ย้ายออกก่อน หรือเลือกที่อื่นด้วย `$env:KARAOKE_DIR"
} else {
    Say "ดาวน์โหลดโปรเจกต์ไปที่ $Dir"
    git clone $RepoUrl $Dir
    if ($LASTEXITCODE -ne 0) { Die "ดาวน์โหลดโปรเจกต์ไม่ได้" }
}

$Reqs = "requirements.txt"
if (Have "nvidia-smi") {
    try {
        & nvidia-smi *> $null
        if ($LASTEXITCODE -eq 0) { $Reqs = "requirements-nvidia.txt" }
    } catch { }
}

$VenvPy = Join-Path $Dir ".venv\Scripts\python.exe"
if (-not (Test-Path $VenvPy)) {
    Say "สร้าง Python environment ($(& $Py --version))"
    & $Py -m venv (Join-Path $Dir ".venv")
    if ($LASTEXITCODE -ne 0) { Die "สร้าง .venv ไม่ได้" }
}
Say "ติดตั้งไลบรารีจาก $Reqs (ครั้งแรกใช้เวลาหลายนาที)"
& $VenvPy -m pip install --upgrade pip --quiet
& $VenvPy -m pip install -r (Join-Path $Dir $Reqs)
if ($LASTEXITCODE -ne 0) { Die "ติดตั้งไลบรารีไม่ได้" }

Say "ติดตั้งคำสั่ง karaoke"
New-Item -ItemType Directory -Force -Path $Bin | Out-Null
$Launcher = Join-Path $Dir "scripts\karaoke.cmd"
Set-Content -Path (Join-Path $Bin "karaoke.cmd") -Encoding ASCII -Value "@call `"$Launcher`" %*"

$UserPath = [Environment]::GetEnvironmentVariable("Path", "User")
$PathNote = ""
if (-not (($UserPath -split ";") -contains $Bin)) {
    $NewPath = if ($UserPath) { "$UserPath;$Bin" } else { $Bin }
    [Environment]::SetEnvironmentVariable("Path", $NewPath, "User")
    $PathNote = "ปิดแล้วเปิด PowerShell ใหม่ 1 ครั้ง แล้วจึงใช้คำสั่ง karaoke"
}
$env:Path = "$env:Path;$Bin"

Say "เสร็จแล้ว"
Write-Host "  เปิดระบบ:   karaoke"
Write-Host "  ตั้ง PIN:    `$env:KARAOKE_ADMIN_PIN = `"123456`"; karaoke"
Write-Host "  หยุดระบบ:   karaoke stop  (หรือกด Ctrl+C ในหน้าต่างที่รันอยู่)"
Write-Host "  อัปเดต:     สั่งคำสั่งติดตั้งเดิมอีกครั้ง"
Write-Host "`n  ครั้งแรก Windows Firewall จะถาม ให้ติ๊ก Private networks แล้วกด Allow"
if ($PathNote) { Write-Host "`n  $PathNote" -ForegroundColor Yellow }
} catch {
    # Die has already said why; anything else unexpected is shown as one plain line.
    if ("$_" -ne "karaoke install failed") {
        Write-Host "`nติดตั้งไม่สำเร็จ: $_" -ForegroundColor Red
    }
}
}
