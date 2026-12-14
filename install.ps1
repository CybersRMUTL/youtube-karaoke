# YouTube Karaoke: install (or update) on Windows 10 / 11 with one command in PowerShell:
#
#   irm https://raw.githubusercontent.com/CybersRMUTL/youtube-karaoke/main/install.ps1 | iex
#
# What it does, each step skipped when already done:
#   1. installs Git, Python 3.13, FFmpeg and Node.js with winget
#   2. downloads the project to %USERPROFILE%\youtube-karaoke ($env:KARAOKE_DIR to choose),
#      or updates it
#   3. makes its Python environment (.venv)
#   4. installs the libraries; Nvidia GPU with 4 GB or more -> requirements-nvidia.txt
#      ($env:KARAOKE_GPU = "1" or "0" decides instead); a changed set gets a new .venv
#   5. puts the `karaoke` command in %LOCALAPPDATA%\Programs\karaoke and adds it to your PATH
# Run it again any time to update. Every problem is reported in Thai as: what went wrong,
# the likely cause, and numbered steps to do next.

& {
$ErrorActionPreference = "Stop"
try {

$RepoUrl = if ($env:KARAOKE_REPO) { $env:KARAOKE_REPO } else { "https://github.com/CybersRMUTL/youtube-karaoke.git" }
$Dir = if ($env:KARAOKE_DIR) { $env:KARAOKE_DIR } else { Join-Path $env:USERPROFILE "youtube-karaoke" }
$Bin = Join-Path $env:LOCALAPPDATA "Programs\karaoke"
$InstallCmd = "irm https://raw.githubusercontent.com/CybersRMUTL/youtube-karaoke/main/install.ps1 | iex"
$Steps = 5

function Step($n, $msg) { Write-Host "`n[$n/$Steps] $msg" -ForegroundColor Magenta }
function Ok($msg) { Write-Host "  OK  $msg" -ForegroundColor Green }
function Info($msg) { Write-Host "  ..  $msg" }
function Wait-Note($msg) { Write-Host "  ..  $msg" -ForegroundColor Yellow }

# Stop with: what went wrong, why it probably happened, and numbered steps to do next.
function Fail($problem, $cause, [string[]]$todo) {
    Write-Host ""
    Write-Host "==================================================================" -ForegroundColor Red
    Write-Host " ติดตั้งยังไม่เสร็จ" -ForegroundColor Red
    Write-Host "==================================================================" -ForegroundColor Red
    Write-Host " ปัญหา:   $problem"
    if ($cause) { Write-Host " สาเหตุ:  $cause" }
    Write-Host ""
    Write-Host " สิ่งที่ต้องทำต่อ:" -ForegroundColor Yellow
    $i = 1
    foreach ($t in $todo) { Write-Host "   $i. $t"; $i++ }
    Write-Host "   $i. สั่งติดตั้งอีกครั้ง (ที่ทำไปแล้วไม่ต้องทำซ้ำ ระบบทำต่อจากเดิม):"
    Write-Host "        $InstallCmd" -ForegroundColor Cyan
    Write-Host ""
    Write-Host " ถ้ายังไม่ได้ ให้ส่งข้อความทั้งหมดในหน้าต่างนี้ให้ผู้ดูแลระบบ"
    throw "karaoke install failed"
}

function Have($cmd) { [bool](Get-Command $cmd -ErrorAction SilentlyContinue) }

# Programs installed a moment ago are on PATH only in new windows: read it again here.
function Refresh-Path {
    $machine = [Environment]::GetEnvironmentVariable("Path", "Machine")
    $user = [Environment]::GetEnvironmentVariable("Path", "User")
    $env:Path = "$machine;$user"
}

# Run a Python and return its path if it is 3.11 or newer.
function Test-Python($exe, [string[]]$pyArgs) {
    try {
        $path = & $exe @pyArgs -c "import sys; print(sys.executable if sys.version_info >= (3, 11) else '')" 2>$null
        if ($LASTEXITCODE -eq 0 -and $path -and (Test-Path $path.Trim())) { return $path.Trim() }
    } catch { }
    return $null
}

# A Python 3.11 or newer (not the Microsoft Store placeholder, which only opens the Store).
# Also looks where the python.org installer puts it, which is not always on PATH yet.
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

# The version of an older Python on PATH, to explain why a new one is installed next to it.
function Old-Python-Version {
    if (-not (Have "python")) { return $null }
    try {
        $v = & python -c "import sys; print('%d.%d.%d' % sys.version_info[:3])" 2>$null
        if ($LASTEXITCODE -eq 0 -and $v) { return $v.Trim() }
    } catch { }
    return $null
}

# Install with winget, then check with $found. Windows runs one installer at a time: if
# another one is busy (Windows Update, a program installing: error 1618), wait and try again.
function Winget-Install($id, $name, [scriptblock]$found) {
    Info "ยังไม่มี $name กำลังติดตั้งให้ (ข้อความภาษาอังกฤษจาก winget ด้านล่างเป็นเรื่องปกติ)"
    $tries = 6
    for ($try = 1; $try -le $tries; $try++) {
        winget install --id $id -e --accept-source-agreements --accept-package-agreements --silent |
            Tee-Object -Variable out | Out-Host
        $code = $LASTEXITCODE
        Refresh-Path
        if (& $found) { Ok "ติดตั้ง $name แล้ว"; return }
        $text = $out | Out-String
        if ($text -notmatch "1618|Another installation") {
            if ($code -eq 0) {
                Fail "ติดตั้ง $name เสร็จแล้ว แต่ PowerShell หน้าต่างนี้ยังมองไม่เห็น" `
                     "Windows จะรู้จักโปรแกรมที่เพิ่งติดตั้งในหน้าต่างที่เปิดใหม่เท่านั้น" `
                     @("ปิดหน้าต่าง PowerShell นี้", "เปิด PowerShell ขึ้นมาใหม่")
            }
            Fail "ติดตั้ง $name ด้วย winget ไม่สำเร็จ (รหัส $code)" `
                 "มักเกิดจากอินเทอร์เน็ตหลุดระหว่างดาวน์โหลด หรือกด No ที่หน้าต่างขออนุญาตของ Windows ดูรายละเอียดในข้อความภาษาอังกฤษด้านบน" `
                 @("ตรวจว่าเครื่องต่ออินเทอร์เน็ตอยู่",
                   "ลองติดตั้ง $name เองด้วยคำสั่ง:  winget install --id $id -e   ถ้ามีหน้าต่างถามว่าอนุญาตไหม ให้กด Yes")
        }
        if ($try -lt $tries) {
            Wait-Note "ยังไม่ใช่ข้อผิดพลาด: Windows กำลังติดตั้งโปรแกรมอื่นอยู่ (มักเป็น Windows Update) ซึ่งติดตั้งพร้อมกันไม่ได้"
            Wait-Note "รอ 30 วินาทีแล้วลองใหม่เอง (ครั้งที่ $try จาก $($tries - 1)) ไม่ต้องทำอะไร"
            Start-Sleep -Seconds 30
        }
    }
    Fail "ติดตั้ง $name ไม่ได้ เพราะ Windows ติดตั้งโปรแกรมอื่นค้างอยู่นานเกิน 2–3 นาที (winget รหัส 1618)" `
         "Windows ติดตั้งโปรแกรมได้ทีละตัว ตอนนี้มีตัวอื่นค้างอยู่ มักเป็น Windows Update ที่รอรีสตาร์ท" `
         @("เปิด Settings > Windows Update ถ้ามีอัปเดตกำลังติดตั้ง ให้รอจนเสร็จ ถ้ามีปุ่ม Restart now ให้กด",
           "ถ้าไม่มีอัปเดตค้าง ให้รีสตาร์ทเครื่อง 1 ครั้ง (วิธีที่แน่นอนที่สุด)",
           "เปิด PowerShell ขึ้นมาใหม่")
}

Write-Host ""
Write-Host "ติดตั้ง YouTube Karaoke" -ForegroundColor Magenta
Write-Host "มี $Steps ขั้น ครั้งแรกใช้เวลาราว 15–30 นาที ส่วนใหญ่คือรอดาวน์โหลด ระหว่างนี้จะมีข้อความภาษาอังกฤษ"
Write-Host "จากโปรแกรมติดตั้งขึ้นเยอะ เป็นเรื่องปกติ ถ้ามีปัญหา สคริปต์จะบอกเป็นภาษาไทยว่าเกิดอะไรและต้องทำอะไรต่อ"

# ---- Where to install ----------------------------------------------------------------
# $env:KARAOKE_DIR wins; an earlier install (found through the karaoke command) is updated
# in place; otherwise ask, suggesting the local drive with the most free space.
function Previous-Install {
    $cmd = Join-Path $Bin "karaoke.cmd"
    if (-not (Test-Path $cmd)) { return $null }
    $m = [regex]::Match((Get-Content $cmd -Raw), '"([^"]+)\\scripts\\karaoke\.cmd"')
    if ($m.Success -and (Test-Path (Join-Path $m.Groups[1].Value ".git"))) { return $m.Groups[1].Value }
    return $null
}

Write-Host ""
Write-Host "ที่ติดตั้ง" -ForegroundColor Magenta
$prev = Previous-Install
if ($env:KARAOKE_DIR) {
    Info "ใช้ที่ตั้งไว้ใน `$env:KARAOKE_DIR"
} elseif ($prev) {
    $Dir = $prev
    Info "เคยติดตั้งไว้แล้ว จะอัปเดตที่เดิม (ถ้าต้องการย้าย ให้ลบโฟลเดอร์เดิมแล้วสั่งติดตั้งใหม่)"
} elseif (Test-Path (Join-Path $Dir ".git")) {
    Info "เคยติดตั้งไว้แล้ว จะอัปเดตที่เดิม (ถ้าต้องการย้าย ให้ลบโฟลเดอร์เดิมแล้วสั่งติดตั้งใหม่)"
} else {
    $disks = @(Get-CimInstance Win32_LogicalDisk -Filter "DriveType=3" -ErrorAction SilentlyContinue |
               Where-Object { $_.FreeSpace } | Sort-Object FreeSpace -Descending)
    if ($disks.Count -gt 0) {
        Write-Host "  ไดรฟ์ในเครื่อง (ระบบเก็บเพลงไว้ในโฟลเดอร์ที่ติดตั้ง ใช้พื้นที่ราว 25 GB):"
        foreach ($d in $disks) {
            Write-Host ("    {0}  ว่าง {1,7:N1} GB จาก {2:N0} GB" -f $d.DeviceID, ($d.FreeSpace / 1GB), ($d.Size / 1GB))
        }
        $best = $disks[0].DeviceID
        if ($best -ne $env:SystemDrive -and $disks[0].FreeSpace -gt 25GB) { $Dir = "$best\youtube-karaoke" }
    }
    Write-Host "  กด Enter เพื่อติดตั้งที่ $Dir หรือพิมพ์โฟลเดอร์อื่น เช่น D:\youtube-karaoke"
    $answer = $null
    try { $answer = Read-Host "  ติดตั้งที่" } catch { }
    if ($answer -and $answer.Trim()) { $Dir = $answer.Trim().Trim('"') }
    $root = [System.IO.Path]::GetPathRoot($Dir)
    if (-not $root -or -not (Test-Path $root)) {
        Fail "ไม่พบไดรฟ์ของ $Dir" "" @("ตรวจชื่อไดรฟ์ แล้วพิมพ์ที่ติดตั้งใหม่ เช่น D:\youtube-karaoke")
    }
}
Ok "ติดตั้งที่ $Dir"

$drive = Get-PSDrive -Name ([System.IO.Path]::GetPathRoot($Dir).Substring(0, 1)) -ErrorAction SilentlyContinue
if ($drive -and $drive.Free -lt 25GB) {
    $freeGB = [math]::Round($drive.Free / 1GB, 1)
    Wait-Note "คำเตือน: ไดรฟ์ $($drive.Name): ว่างอยู่ $freeGB GB ควรว่างอย่างน้อย 25 GB (โปรแกรมและ AI ราว 5 GB เก็บเพลงอีก 20 GB)"
}

# ---- 1. Tools ------------------------------------------------------------------------
Step 1 "ตรวจโปรแกรมที่ต้องใช้ (Git, Python, FFmpeg, Node.js)"
if (-not (Have "winget")) {
    Fail "ไม่พบ winget ซึ่งเป็นตัวติดตั้งโปรแกรมของ Windows" `
         "Windows 10 รุ่นเก่า หรือยังไม่ได้อัปเดตแอป App Installer" `
         @("เปิด Microsoft Store ค้นหา App Installer แล้วกด Install หรือ Update",
           "ปิดแล้วเปิด PowerShell ขึ้นมาใหม่")
}
if (Have "git") { Ok "Git" } else { Winget-Install "Git.Git" "Git" { Have "git" } }
if (Find-Python) {
    Ok "Python ($(& (Find-Python) --version))"
} else {
    $old = Old-Python-Version
    if ($old) { Info "เครื่องมี Python $old อยู่แล้ว แต่ระบบต้องใช้ 3.11 ขึ้นไป จะติดตั้ง 3.13 เพิ่ม (ไม่ลบตัวเดิม)" }
    Winget-Install "Python.Python.3.13" "Python 3.13" { [bool](Find-Python) }
}
if (Have "ffmpeg") { Ok "FFmpeg" } else { Winget-Install "Gyan.FFmpeg" "FFmpeg" { Have "ffmpeg" } }
if (Have "node") { Ok "Node.js" } else { Winget-Install "OpenJS.NodeJS.LTS" "Node.js" { Have "node" } }
$Py = Find-Python

# ---- 2. Project ----------------------------------------------------------------------
if (Test-Path (Join-Path $Dir ".git")) {
    Step 2 "อัปเดตโปรเจกต์ใน $Dir"
    git -C $Dir pull --ff-only
    if ($LASTEXITCODE -ne 0) {
        Fail "อัปเดตโปรเจกต์ใน $Dir ไม่ได้" `
             "อินเทอร์เน็ตหลุด หรือมีไฟล์ในโฟลเดอร์นั้นถูกแก้ไข ระบบจึงไม่อัปเดตทับให้" `
             @("ตรวจว่าเครื่องต่ออินเทอร์เน็ตอยู่",
               "ดูว่าไฟล์ไหนถูกแก้ด้วยคำสั่ง:  git -C `"$Dir`" status",
               "ถ้าไม่ได้ตั้งใจแก้ไฟล์เหล่านั้น คืนค่าเดิมด้วย:  git -C `"$Dir`" checkout -- .   (การแก้ไขในไฟล์เหล่านั้นจะหายไป)")
    }
    Ok "โปรเจกต์เป็นรุ่นล่าสุดแล้ว"
} elseif ((Test-Path $Dir) -and (Get-ChildItem -Force $Dir | Select-Object -First 1)) {
    Step 2 "ดาวน์โหลดโปรเจกต์"
    Fail "มีโฟลเดอร์ $Dir อยู่แล้ว แต่ไม่ใช่โปรเจกต์นี้" `
         "สคริปต์จะไม่เขียนทับโฟลเดอร์ที่มีของอยู่ เพื่อไม่ให้ไฟล์ของคุณหาย" `
         @("ย้ายหรือเปลี่ยนชื่อโฟลเดอร์ $Dir",
           "หรือเลือกที่ติดตั้งอื่น โดยสั่งก่อนติดตั้ง:  `$env:KARAOKE_DIR = `"D:\youtube-karaoke`"")
} else {
    Step 2 "ดาวน์โหลดโปรเจกต์ไปที่ $Dir"
    git clone $RepoUrl $Dir
    if ($LASTEXITCODE -ne 0) {
        if (Test-Path (Join-Path $Dir ".git")) { Remove-Item -Recurse -Force $Dir -ErrorAction SilentlyContinue }
        Fail "ดาวน์โหลดโปรเจกต์จาก GitHub ไม่ได้" `
             "อินเทอร์เน็ตหลุด หรือเครือข่ายนี้ปิดกั้น github.com" `
             @("ตรวจว่าเครื่องต่ออินเทอร์เน็ตอยู่ และเปิด https://github.com ในเบราว์เซอร์ได้")
    }
    Ok "ดาวน์โหลดแล้ว"
}

# ---- Which library set: GPU (Nvidia, 4 GB or more) or CPU --------------------------------
# A small card (e.g. GeForce GT 1030, 2 GB) gains little and may not run CUDA at all, while
# the GPU set adds several GB. $env:KARAOKE_GPU = "1" / "0" decides it instead.
$Reqs = "requirements.txt"
$gpuNote = ""
if ($env:KARAOKE_GPU -eq "1") {
    $Reqs = "requirements-nvidia.txt"; $gpuNote = "ใช้ชุดการ์ดจอ Nvidia ตามที่ตั้ง KARAOKE_GPU=1"
} elseif ($env:KARAOKE_GPU -eq "0") {
    $gpuNote = "ใช้ชุด CPU ตามที่ตั้ง KARAOKE_GPU=0"
} elseif (Have "nvidia-smi") {
    $gpu = $null
    try {
        $gpu = @(& nvidia-smi --query-gpu=name,memory.total --format=csv,noheader,nounits 2>$null) |
               Where-Object { $_ -match ',\s*\d+' } |
               ForEach-Object { $n, $m = $_ -split ',\s*'; [pscustomobject]@{ Name = $n.Trim(); MiB = [int]$m } } |
               Sort-Object MiB -Descending | Select-Object -First 1
    } catch { }
    if ($gpu -and $gpu.MiB -ge 3800) {
        $Reqs = "requirements-nvidia.txt"
        $gpuNote = "พบการ์ดจอ $($gpu.Name) ($([math]::Round($gpu.MiB / 1024, 1)) GB) จะใช้ชุดที่ใช้การ์ดจอช่วยประมวลผล"
    } elseif ($gpu) {
        $gpuNote = "พบการ์ดจอ $($gpu.Name) แต่หน่วยความจำมีแค่ $([math]::Round($gpu.MiB / 1024, 1)) GB (ต้อง 4 GB ขึ้นไป) จะใช้ชุด CPU ซึ่งใช้ได้ทุกฟีเจอร์และเล็กกว่าหลาย GB"
    }
}

# ---- 3. Python environment -----------------------------------------------------------
Step 3 "เตรียม Python environment (.venv)"
$VenvPy = Join-Path $Dir ".venv\Scripts\python.exe"
$Venv = Join-Path $Dir ".venv"
$SetFile = Join-Path $Venv "karaoke-set.txt"
if (Test-Path $VenvPy) {
    # The GPU and CPU sets can't share one .venv (onnxruntime vs onnxruntime-gpu): when
    # the set changes, start a new one.
    $had = $null
    if (Test-Path $SetFile) { $had = (Get-Content $SetFile -Raw).Trim() }
    elseif (Get-ChildItem (Join-Path $Venv "Lib\site-packages") -Filter "onnxruntime_gpu-*" -ErrorAction SilentlyContinue) { $had = "requirements-nvidia.txt" }
    elseif (Test-Path (Join-Path $Venv "Lib\site-packages\onnxruntime")) { $had = "requirements.txt" }
    if ($had -and $had -ne $Reqs) {
        $what = @{ "requirements.txt" = "ชุด CPU"; "requirements-nvidia.txt" = "ชุดการ์ดจอ Nvidia" }
        Info "เดิมติดตั้ง$($what[$had]) รอบนี้ใช้$($what[$Reqs]) ซึ่งติดตั้งทับกันไม่ได้ จะสร้าง .venv ใหม่ (เพลงและการตั้งค่าอยู่ครบ)"
        Remove-Item -Recurse -Force $Venv -ErrorAction SilentlyContinue
        if (Test-Path $Venv) {
            Fail "ลบ .venv เดิมไม่ได้" "ระบบคาราโอเกะอาจเปิดอยู่ ไฟล์จึงถูกใช้งาน" `
                 @("ปิดระบบด้วยคำสั่ง  karaoke stop  หรือปิดหน้าต่างที่รันระบบอยู่")
        }
    }
}
if (Test-Path $VenvPy) {
    Ok "มีอยู่แล้ว ($(& $VenvPy --version))"
} else {
    if (Test-Path $Venv) { Remove-Item -Recurse -Force $Venv -ErrorAction SilentlyContinue }
    & $Py -m venv $Venv
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path $VenvPy)) {
        Fail "สร้าง Python environment ในโฟลเดอร์ $Venv ไม่ได้" `
             "ดิสก์เต็ม หรือโปรแกรมป้องกันไวรัสบล็อกการสร้างไฟล์" `
             @("ตรวจว่าไดรฟ์ที่ติดตั้งยังมีที่ว่าง",
               "ลบโฟลเดอร์ $Venv (ถ้ามี)")
    }
    Ok "สร้างแล้ว ($(& $VenvPy --version))"
}

# ---- 4. Libraries --------------------------------------------------------------------
Step 4 "ติดตั้งไลบรารี ($Reqs) ครั้งแรกใช้เวลาหลายนาที"
if ($gpuNote) { Info $gpuNote }
& $VenvPy -m pip install --upgrade pip --quiet --disable-pip-version-check
& $VenvPy -m pip install -r (Join-Path $Dir $Reqs) --disable-pip-version-check
if ($LASTEXITCODE -ne 0) {
    $free = ""
    if ($drive) { $free = " (ตอนนี้ไดรฟ์ $($drive.Name): ว่าง $([math]::Round((Get-PSDrive $drive.Name).Free / 1GB, 1)) GB)" }
    Fail "ติดตั้งไลบรารี Python ไม่สำเร็จ" `
         "มักเกิดจากอินเทอร์เน็ตหลุดหรือช้าระหว่างดาวน์โหลด หรือดิสก์เต็ม$free ดูรายละเอียดในข้อความภาษาอังกฤษด้านบน" `
         @("ตรวจว่าเครื่องต่ออินเทอร์เน็ตอยู่",
           "ตรวจว่าไดรฟ์ที่ติดตั้งว่างอย่างน้อย 10 GB")
}
Set-Content -Path $SetFile -Value $Reqs -Encoding ascii
Ok "ติดตั้งไลบรารีแล้ว"

# ---- 5. The karaoke command ----------------------------------------------------------
Step 5 "ตั้งคำสั่ง karaoke"
New-Item -ItemType Directory -Force -Path $Bin | Out-Null
$Launcher = Join-Path $Dir "scripts\karaoke.cmd"
Set-Content -Path (Join-Path $Bin "karaoke.cmd") -Encoding ASCII -Value "@call `"$Launcher`" %*"
$UserPath = [Environment]::GetEnvironmentVariable("Path", "User")
if (-not (($UserPath -split ";") -contains $Bin)) {
    $NewPath = if ($UserPath) { "$UserPath;$Bin" } else { $Bin }
    [Environment]::SetEnvironmentVariable("Path", $NewPath, "User")
}
Ok "ใช้คำสั่ง karaoke ได้จากทุกโฟลเดอร์ (ในหน้าต่าง PowerShell ที่เปิดใหม่)"

Write-Host ""
Write-Host "==================================================================" -ForegroundColor Green
Write-Host " ติดตั้งเสร็จแล้ว" -ForegroundColor Green
Write-Host "==================================================================" -ForegroundColor Green
Write-Host " ขั้นต่อไป:"
Write-Host "   1. ปิดหน้าต่าง PowerShell นี้ แล้วเปิดใหม่"
Write-Host "   2. พิมพ์  karaoke  แล้วกด Enter เพื่อเปิดระบบ"
Write-Host "      (ตั้งรหัส PIN เอง:  `$env:KARAOKE_ADMIN_PIN = `"123456`"; karaoke)"
Write-Host "   3. ครั้งแรก Windows Firewall จะถาม ให้ติ๊ก Private networks แล้วกด Allow access"
Write-Host "      ไม่อย่างนั้นมือถือจะเข้าไม่ได้"
Write-Host "   4. เปิดลิงก์ที่ขึ้นบนจอใน Chrome: หน้าเวที หน้าควบคุม (ใส่ PIN) และ QR ให้แขก"
Write-Host ""
Write-Host " ปิดระบบ: karaoke stop   อัปเดต: สั่งคำสั่งติดตั้งนี้อีกครั้ง"

} catch {
    # Fail has already explained; anything unexpected still gets what to do next.
    if ("$_" -ne "karaoke install failed") {
        Write-Host ""
        Write-Host "==================================================================" -ForegroundColor Red
        Write-Host " ติดตั้งยังไม่เสร็จ: เกิดข้อผิดพลาดที่สคริปต์ไม่ได้คาดไว้" -ForegroundColor Red
        Write-Host "==================================================================" -ForegroundColor Red
        Write-Host " รายละเอียด: $_"
        Write-Host ""
        Write-Host " สิ่งที่ต้องทำต่อ:" -ForegroundColor Yellow
        Write-Host "   1. ปิดแล้วเปิด PowerShell ใหม่ แล้วสั่งติดตั้งอีกครั้ง:"
        Write-Host "        $InstallCmd" -ForegroundColor Cyan
        Write-Host "   2. ถ้ายังไม่ได้ ให้ส่งข้อความทั้งหมดในหน้าต่างนี้ให้ผู้ดูแลระบบ"
    }
}
}
