#!/usr/bin/env bash
# YouTube Karaoke: install (or update) on macOS or Linux with one command:
#
#   curl -fsSL https://raw.githubusercontent.com/CybersRMUTL/youtube-karaoke/main/install.sh | bash
#
# What it does, each step skipped when already done:
#   1. installs git, Python 3.11+, ffmpeg and Node.js (Homebrew on macOS; apt, dnf or
#      pacman on Linux, which ask for your password)
#   2. downloads the project to ~/youtube-karaoke (KARAOKE_DIR=... to choose), or updates it
#   3. makes its Python environment (.venv)
#   4. installs the libraries; Nvidia GPU with 4 GB or more on Linux -> requirements-nvidia.txt
#      (KARAOKE_GPU=1 or 0 decides instead); a changed set gets a new .venv
#   5. puts the `karaoke` command in ~/.local/bin and adds that folder to PATH
# Run it again any time to update. Every problem is reported in Thai as: what went wrong,
# the likely cause, and numbered steps to do next.
set -Eeuo pipefail

REPO_URL="${KARAOKE_REPO:-https://github.com/CybersRMUTL/youtube-karaoke.git}"
DIR="${KARAOKE_DIR:-$HOME/youtube-karaoke}"
BIN="$HOME/.local/bin"
INSTALL_CMD="curl -fsSL https://raw.githubusercontent.com/CybersRMUTL/youtube-karaoke/main/install.sh | bash"
STEPS=5

RED=$'\033[1;31m' GREEN=$'\033[1;32m' YELLOW=$'\033[1;33m' MAGENTA=$'\033[1;35m' CYAN=$'\033[36m' OFF=$'\033[0m'
LINE="=================================================================="

step() { printf '\n%s[%s/%s] %s%s\n' "$MAGENTA" "$1" "$STEPS" "$2" "$OFF"; }
ok() { printf '  %sOK%s  %s\n' "$GREEN" "$OFF" "$*"; }
info() { printf '  ..  %s\n' "$*"; }
wait_note() { printf '  %s..  %s%s\n' "$YELLOW" "$*" "$OFF"; }
have() { command -v "$1" >/dev/null 2>&1; }

# fail "problem" "likely cause" "step" "step" ...: explain and stop.
fail() {
  local problem="$1" cause="$2" i=1
  shift 2
  {
    printf '\n%s%s\n ติดตั้งยังไม่เสร็จ\n%s%s\n' "$RED" "$LINE" "$LINE" "$OFF"
    printf ' ปัญหา:   %s\n' "$problem"
    [ -n "$cause" ] && printf ' สาเหตุ:  %s\n' "$cause"
    printf '\n%s สิ่งที่ต้องทำต่อ:%s\n' "$YELLOW" "$OFF"
    for t in "$@"; do printf '   %s. %s\n' "$i" "$t"; i=$((i + 1)); done
    printf '   %s. สั่งติดตั้งอีกครั้ง (ที่ทำไปแล้วไม่ต้องทำซ้ำ ระบบทำต่อจากเดิม):\n' "$i"
    printf '        %s%s%s\n\n' "$CYAN" "$INSTALL_CMD" "$OFF"
    printf ' ถ้ายังไม่ได้ ให้ส่งข้อความทั้งหมดในหน้าต่างนี้ให้ผู้ดูแลระบบ\n'
  } >&2
  exit 1
}

# Anything that stops the script without going through fail still says what to do.
on_error() {
  local code=$? line=$1
  fail "เกิดข้อผิดพลาดที่สคริปต์ไม่ได้คาดไว้ (บรรทัด $line รหัส $code)" \
    "ดูข้อความด้านบนว่าคำสั่งไหนล้มเหลว" \
    "ตรวจว่าเครื่องต่ออินเทอร์เน็ตอยู่ แล้วเปิด Terminal ใหม่"
}

# A Python 3.11 or newer: python3.13, python3.12, python3.11, then python3.
find_python() {
  local p
  for p in python3.13 python3.12 python3.11 python3; do
    if have "$p" && "$p" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)' 2>/dev/null; then
      command -v "$p"
      return 0
    fi
  done
  return 1
}

free_gb() { df -Pk "$1" 2>/dev/null | awk 'NR==2 {printf "%.1f", $4 / 1048576}'; }

brew_env() {
  local b
  for b in /opt/homebrew/bin/brew /usr/local/bin/brew; do
    if [ -x "$b" ]; then eval "$("$b" shellenv)"; return 0; fi
  done
  return 1
}

install_tools_macos() {
  have brew || brew_env || true
  if ! have brew; then
    info "ยังไม่มี Homebrew (ตัวติดตั้งโปรแกรมของ Mac) กำลังติดตั้งให้"
    info "จะถามรหัสผ่านที่ใช้เข้าเครื่อง (พิมพ์แล้วไม่เห็นตัวอักษรเป็นเรื่องปกติ) และอาจให้กด Enter เพื่อยืนยัน"
    /bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)" </dev/tty ||
      fail "ติดตั้ง Homebrew ไม่สำเร็จ" \
        "อินเทอร์เน็ตหลุด ใส่รหัสผ่านผิด หรือกดยกเลิกระหว่างติดตั้ง" \
        "ตรวจว่าเครื่องต่ออินเทอร์เน็ตอยู่" \
        "ถ้ามีหน้าต่างให้ติดตั้ง Command Line Tools ให้กด Install แล้วรอจนเสร็จ"
    brew_env || fail "ติดตั้ง Homebrew แล้ว แต่ Terminal หน้าต่างนี้ยังมองไม่เห็น" "" \
      "ปิด Terminal แล้วเปิดใหม่"
    ok "ติดตั้ง Homebrew แล้ว"
  fi
  local want=()
  if have git; then ok "Git"; else want+=(git); fi
  if find_python >/dev/null; then ok "Python ($("$(find_python)" --version))"; else want+=(python@3.13); fi
  if have ffmpeg; then ok "ffmpeg"; else want+=(ffmpeg); fi
  if have node; then ok "Node.js"; else want+=(node); fi
  [ ${#want[@]} -eq 0 ] && return 0
  info "กำลังติดตั้ง ${want[*]} ด้วย Homebrew (ข้อความภาษาอังกฤษด้านล่างเป็นเรื่องปกติ)"
  brew install "${want[@]}" ||
    fail "ติดตั้ง ${want[*]} ด้วย Homebrew ไม่สำเร็จ" \
      "มักเกิดจากอินเทอร์เน็ตหลุดระหว่างดาวน์โหลด ดูรายละเอียดในข้อความภาษาอังกฤษด้านบน" \
      "ตรวจว่าเครื่องต่ออินเทอร์เน็ตอยู่" \
      "ลองสั่งเอง:  brew update && brew install ${want[*]}"
  ok "ติดตั้ง ${want[*]} แล้ว"
}

# apt / dnf / pacman, waiting while another installer holds the package lock (an update
# running in the background) instead of failing at once.
linux_install() {
  local sudo="" try out
  [ "$(id -u)" -ne 0 ] && sudo="sudo"
  for try in 1 2 3 4 5 6; do
    if have apt-get; then
      out="$( { $sudo apt-get update && $sudo apt-get install -y git python3 python3-venv python3-pip ffmpeg nodejs; } 2>&1 | tee /dev/stderr)" && return 0
    elif have dnf; then
      out="$($sudo dnf install -y git python3 python3-pip ffmpeg nodejs 2>&1 | tee /dev/stderr)" && return 0
    elif have pacman; then
      out="$($sudo pacman -Sy --needed --noconfirm git python python-pip ffmpeg nodejs 2>&1 | tee /dev/stderr)" && return 0
    fi
    if ! grep -qiE 'could not get lock|unable to lock|database is locked|lock file|another process' <<<"$out"; then
      return 1
    fi
    if [ "$try" -lt 6 ]; then
      wait_note "ยังไม่ใช่ข้อผิดพลาด: เครื่องกำลังติดตั้งหรืออัปเดตโปรแกรมอื่นอยู่ ซึ่งติดตั้งพร้อมกันไม่ได้"
      wait_note "รอ 30 วินาทีแล้วลองใหม่เอง (ครั้งที่ $try จาก 5) ไม่ต้องทำอะไร"
      sleep 30
    fi
  done
  return 2
}

install_tools_linux() {
  local want=()
  if have git; then ok "Git"; else want+=(git); fi
  if find_python >/dev/null; then ok "Python ($("$(find_python)" --version))"; else want+=(python); fi
  if have ffmpeg; then ok "ffmpeg"; else want+=(ffmpeg); fi
  if have node; then ok "Node.js"; else want+=(node); fi
  # The venv module is a separate package on Debian/Ubuntu.
  if have apt-get; then
    local py
    py="$(find_python || true)"
    if [ -n "$py" ] && ! "$py" -c 'import ensurepip' 2>/dev/null; then
      want+=(python3-venv)
    fi
  fi
  [ ${#want[@]} -eq 0 ] && return 0
  if ! have apt-get && ! have dnf && ! have pacman; then
    fail "เครื่องนี้ไม่มีตัวติดตั้งโปรแกรมที่สคริปต์รู้จัก (apt, dnf หรือ pacman)" "" \
      "ติดตั้ง git, Python 3.11 ขึ้นไป, ffmpeg และ Node.js ด้วยวิธีของระบบนี้เอง"
  fi
  info "กำลังติดตั้ง ${want[*]} (จะถามรหัสผ่านเครื่องสำหรับ sudo พิมพ์แล้วไม่เห็นตัวอักษรเป็นเรื่องปกติ)"
  local rc=0
  linux_install || rc=$?
  case $rc in
    0) ok "ติดตั้งโปรแกรมแล้ว" ;;
    2) fail "ติดตั้งโปรแกรมไม่ได้ เพราะเครื่องกำลังติดตั้งหรืออัปเดตโปรแกรมอื่นค้างอยู่นานเกิน 2–3 นาที" \
         "ระบบติดตั้งโปรแกรมได้ทีละตัว มักเป็นการอัปเดตอัตโนมัติที่ทำงานอยู่เบื้องหลัง" \
         "รอให้การอัปเดตของระบบทำงานเสร็จ (เช่น ปิดหน้าต่าง Software Updater ถ้าเปิดอยู่)" \
         "ถ้ายังค้าง ให้รีสตาร์ทเครื่อง 1 ครั้ง" ;;
    *) fail "ติดตั้ง ${want[*]} ไม่สำเร็จ" \
         "มักเกิดจากอินเทอร์เน็ตหลุด ใส่รหัสผ่าน sudo ผิด หรือบัญชีนี้ไม่มีสิทธิ์ sudo ดูรายละเอียดในข้อความภาษาอังกฤษด้านบน" \
         "ตรวจว่าเครื่องต่ออินเทอร์เน็ตอยู่ และบัญชีนี้ใช้ sudo ได้" ;;
  esac
}

# Which library set: requirements-nvidia.txt for an Nvidia GPU with 4 GB or more (Linux),
# else requirements.txt. A small card (e.g. GeForce GT 1030, 2 GB) gains little and may not
# run CUDA at all, while the GPU set adds several GB. KARAOKE_GPU=1 / 0 decides instead.
# Sets REQS and GPU_NOTE.
choose_reqs() {
  REQS="requirements.txt" GPU_NOTE=""
  [ "$(uname -s)" = "Linux" ] || return 0
  case "${KARAOKE_GPU:-}" in
    1) REQS="requirements-nvidia.txt" GPU_NOTE="ใช้ชุดการ์ดจอ Nvidia ตามที่ตั้ง KARAOKE_GPU=1"; return 0 ;;
    0) GPU_NOTE="ใช้ชุด CPU ตามที่ตั้ง KARAOKE_GPU=0"; return 0 ;;
  esac
  have nvidia-smi || return 0
  local line name mib
  line="$(nvidia-smi --query-gpu=memory.total,name --format=csv,noheader,nounits 2>/dev/null |
    sort -t, -k1,1 -rn | head -1 || true)"
  mib="$(printf '%s' "$line" | cut -d, -f1 | tr -dc '0-9')"
  name="$(printf '%s' "$line" | cut -d, -f2- | sed 's/^ *//')"
  [ -n "$mib" ] || return 0
  local gb
  gb="$(awk -v m="$mib" 'BEGIN { printf "%.1f", m / 1024 }')"
  if [ "$mib" -ge 3800 ]; then
    REQS="requirements-nvidia.txt"
    GPU_NOTE="พบการ์ดจอ $name ($gb GB) จะใช้ชุดที่ใช้การ์ดจอช่วยประมวลผล"
  else
    GPU_NOTE="พบการ์ดจอ $name แต่หน่วยความจำมีแค่ $gb GB (ต้อง 4 GB ขึ้นไป) จะใช้ชุด CPU ซึ่งใช้ได้ทุกฟีเจอร์และเล็กกว่าหลาย GB"
  fi
}

# The set an existing .venv was made with: its karaoke-set.txt, else what is installed.
venv_set() {
  local venv="$1"
  if [ -f "$venv/karaoke-set.txt" ]; then tr -d '[:space:]' <"$venv/karaoke-set.txt"
  elif ls -d "$venv"/lib/python3*/site-packages/onnxruntime_gpu-* >/dev/null 2>&1; then echo requirements-nvidia.txt
  elif ls -d "$venv"/lib/python3*/site-packages/onnxruntime >/dev/null 2>&1; then echo requirements.txt
  fi
}

# Everything below runs inside main, called on the last line: with `curl ... | bash` the
# whole script is read before anything runs, so no step can swallow the rest of it.
main() {
trap 'on_error $LINENO' ERR

printf '\n%sติดตั้ง YouTube Karaoke%s\n' "$MAGENTA" "$OFF"
printf 'มี %s ขั้น ครั้งแรกใช้เวลาราว 15–30 นาที ส่วนใหญ่คือรอดาวน์โหลด ระหว่างนี้จะมีข้อความภาษาอังกฤษ\n' "$STEPS"
printf 'จากโปรแกรมติดตั้งขึ้นเยอะ เป็นเรื่องปกติ ถ้ามีปัญหา สคริปต์จะบอกเป็นภาษาไทยว่าเกิดอะไรและต้องทำอะไรต่อ\n'
# ---- Where to install ----------------------------------------------------------------
# KARAOKE_DIR wins; an earlier install (found through the karaoke command) is updated in
# place; otherwise ask, with the free space shown (needs a terminal: curl | bash reads the
# answer from /dev/tty; without one the default is used).
printf '\n%sที่ติดตั้ง%s\n' "$MAGENTA" "$OFF"
local prev=""
if [ -L "$BIN/karaoke" ]; then
  prev="$(readlink "$BIN/karaoke")"
  prev="${prev%/scripts/karaoke}"
  [ -d "$prev/.git" ] || prev=""
fi
if [ -n "${KARAOKE_DIR:-}" ]; then
  info "ใช้ที่ตั้งไว้ใน KARAOKE_DIR"
elif [ -n "$prev" ]; then
  DIR="$prev"
  info "เคยติดตั้งไว้แล้ว จะอัปเดตที่เดิม (ถ้าต้องการย้าย ให้ลบโฟลเดอร์เดิมแล้วสั่งติดตั้งใหม่)"
elif [ -d "$DIR/.git" ]; then
  info "เคยติดตั้งไว้แล้ว จะอัปเดตที่เดิม (ถ้าต้องการย้าย ให้ลบโฟลเดอร์เดิมแล้วสั่งติดตั้งใหม่)"
else
  info "ระบบเก็บเพลงไว้ในโฟลเดอร์ที่ติดตั้ง ใช้พื้นที่ราว 25 GB ที่ $DIR ว่าง $(free_gb "$HOME") GB"
  if [ "$(uname -s)" = "Darwin" ] && ls -d /Volumes/*/ >/dev/null 2>&1; then
    local v
    for v in /Volumes/*/; do
      [ -w "$v" ] && [ "$(df -P "$v" | awk 'NR==2 {print $6}')" != "/" ] &&
        info "ไดรฟ์ ${v%/}  ว่าง $(free_gb "$v") GB"
    done
  fi
  local answer=""
  if [ -r /dev/tty ] && { : </dev/tty; } 2>/dev/null; then
    printf '  กด Enter เพื่อติดตั้งที่ %s หรือพิมพ์โฟลเดอร์อื่น\n  ติดตั้งที่: ' "$DIR"
    read -r answer </dev/tty || answer=""
  fi
  if [ -n "$answer" ]; then
    case "$answer" in
      "~") answer="$HOME" ;;
      "~/"*) answer="$HOME/${answer#"~/"}" ;;
      /*) ;;
      *) answer="$PWD/$answer" ;;
    esac
    DIR="${answer%/}"
  fi
  if [ -e "$DIR" ] && [ ! -d "$DIR/.git" ] && [ -n "$(ls -A "$DIR" 2>/dev/null)" ]; then
    : # reported in step 2 with what to do
  elif ! mkdir -p "$(dirname "$DIR")" 2>/dev/null || [ ! -w "$(dirname "$DIR")" ]; then
    fail "สร้างหรือเขียนโฟลเดอร์ $(dirname "$DIR") ไม่ได้" "บัญชีนี้ไม่มีสิทธิ์เขียนที่นั่น" \
      "เลือกที่ติดตั้งที่อยู่ในโฟลเดอร์ของคุณเอง เช่น $HOME/youtube-karaoke"
  fi
fi
ok "ติดตั้งที่ $DIR"

local free
free="$(free_gb "$(dirname "$DIR")")"
if [ -n "$free" ] && awk -v f="$free" 'BEGIN { exit !(f < 25) }'; then
  wait_note "คำเตือน: ดิสก์ว่างอยู่ $free GB ควรว่างอย่างน้อย 25 GB (โปรแกรมและ AI ราว 5 GB เก็บเพลงอีก 20 GB)"
fi

# ---- 1. Tools ------------------------------------------------------------------------
step 1 "ตรวจโปรแกรมที่ต้องใช้ (Git, Python, ffmpeg, Node.js)"
case "$(uname -s)" in
  Darwin)
    [ "$(uname -m)" = "arm64" ] || wait_note "Mac รุ่น Intel ใช้ได้ แต่ AI แยกเสียงจะช้ากว่า Apple Silicon มาก"
    install_tools_macos
    ;;
  Linux) install_tools_linux ;;
  *) fail "สคริปต์นี้ใช้กับ macOS และ Linux เท่านั้น" "" \
       "บน Windows ให้เปิด PowerShell แล้วใช้:  irm https://raw.githubusercontent.com/CybersRMUTL/youtube-karaoke/main/install.ps1 | iex" ;;
esac
local PY
PY="$(find_python)" || fail "ติดตั้งแล้วแต่ยังไม่พบ Python 3.11 ขึ้นไป" \
  "Terminal หน้าต่างนี้ยังมองไม่เห็นโปรแกรมที่เพิ่งติดตั้ง หรือระบบนี้มี Python รุ่นเก่ากว่า 3.11 เท่านั้น" \
  "ปิด Terminal แล้วเปิดใหม่" \
  "ตรวจรุ่นด้วย python3 --version ถ้าต่ำกว่า 3.11 ให้ติดตั้งรุ่นใหม่ของระบบนี้"
have ffmpeg || fail "ยังไม่พบ ffmpeg" "" "ปิด Terminal แล้วเปิดใหม่"
have node || fail "ยังไม่พบ Node.js" "" "ปิด Terminal แล้วเปิดใหม่"

# ---- 2. Project ----------------------------------------------------------------------
if [ -d "$DIR/.git" ]; then
  step 2 "อัปเดตโปรเจกต์ใน $DIR"
  git -C "$DIR" pull --ff-only ||
    fail "อัปเดตโปรเจกต์ใน $DIR ไม่ได้" \
      "อินเทอร์เน็ตหลุด หรือมีไฟล์ในโฟลเดอร์นั้นถูกแก้ไข ระบบจึงไม่อัปเดตทับให้" \
      "ตรวจว่าเครื่องต่ออินเทอร์เน็ตอยู่" \
      "ดูว่าไฟล์ไหนถูกแก้ด้วยคำสั่ง:  git -C \"$DIR\" status" \
      "ถ้าไม่ได้ตั้งใจแก้ไฟล์เหล่านั้น คืนค่าเดิมด้วย:  git -C \"$DIR\" checkout -- .   (การแก้ไขในไฟล์เหล่านั้นจะหายไป)"
  ok "โปรเจกต์เป็นรุ่นล่าสุดแล้ว"
elif [ -e "$DIR" ] && [ -n "$(ls -A "$DIR" 2>/dev/null)" ]; then
  step 2 "ดาวน์โหลดโปรเจกต์"
  fail "มีโฟลเดอร์ $DIR อยู่แล้ว แต่ไม่ใช่โปรเจกต์นี้" \
    "สคริปต์จะไม่เขียนทับโฟลเดอร์ที่มีของอยู่ เพื่อไม่ให้ไฟล์ของคุณหาย" \
    "ย้ายหรือเปลี่ยนชื่อโฟลเดอร์ $DIR" \
    "หรือเลือกที่ติดตั้งอื่น โดยใส่ KARAOKE_DIR=/ที่อื่น ไว้หน้าคำว่า bash ในคำสั่งติดตั้ง"
else
  step 2 "ดาวน์โหลดโปรเจกต์ไปที่ $DIR"
  git clone "$REPO_URL" "$DIR" || {
    if [ -d "$DIR/.git" ]; then rm -rf "$DIR"; fi
    fail "ดาวน์โหลดโปรเจกต์จาก GitHub ไม่ได้" \
      "อินเทอร์เน็ตหลุด หรือเครือข่ายนี้ปิดกั้น github.com" \
      "ตรวจว่าเครื่องต่ออินเทอร์เน็ตอยู่ และเปิด https://github.com ในเบราว์เซอร์ได้"
  }
  ok "ดาวน์โหลดแล้ว"
fi

# ---- 3. Python environment -----------------------------------------------------------
choose_reqs
step 3 "เตรียม Python environment (.venv)"
if [ -x "$DIR/.venv/bin/python" ]; then
  # The GPU and CPU sets can't share one .venv (onnxruntime vs onnxruntime-gpu).
  local had
  had="$(venv_set "$DIR/.venv")"
  if [ -n "$had" ] && [ "$had" != "$REQS" ]; then
    local from="ชุด CPU" to="ชุด CPU"
    [ "$had" = "requirements-nvidia.txt" ] && from="ชุดการ์ดจอ Nvidia"
    [ "$REQS" = "requirements-nvidia.txt" ] && to="ชุดการ์ดจอ Nvidia"
    info "เดิมติดตั้ง$from รอบนี้ใช้$to ซึ่งติดตั้งทับกันไม่ได้ จะสร้าง .venv ใหม่ (เพลงและการตั้งค่าอยู่ครบ)"
    rm -rf "$DIR/.venv"
  fi
fi
if [ -x "$DIR/.venv/bin/python" ]; then
  ok "มีอยู่แล้ว ($("$DIR/.venv/bin/python" --version))"
else
  rm -rf "$DIR/.venv"
  "$PY" -m venv "$DIR/.venv" && [ -x "$DIR/.venv/bin/python" ] ||
    fail "สร้าง Python environment ในโฟลเดอร์ $DIR/.venv ไม่ได้" \
      "ดิสก์เต็ม หรือระบบนี้ยังไม่มีโมดูล venv ของ Python" \
      "ตรวจว่าดิสก์ยังมีที่ว่าง (ตอนนี้ว่าง $(free_gb "$DIR") GB)" \
      "บน Ubuntu/Debian ติดตั้งด้วย:  sudo apt install python3-venv"
  ok "สร้างแล้ว ($("$DIR/.venv/bin/python" --version))"
fi

# ---- 4. Libraries --------------------------------------------------------------------
local reqs="$REQS"
step 4 "ติดตั้งไลบรารี ($reqs) ครั้งแรกใช้เวลาหลายนาที"
if [ -n "$GPU_NOTE" ]; then info "$GPU_NOTE"; fi
{ "$DIR/.venv/bin/python" -m pip install --upgrade pip --quiet --disable-pip-version-check &&
  "$DIR/.venv/bin/python" -m pip install -r "$DIR/$reqs" --disable-pip-version-check; } ||
  fail "ติดตั้งไลบรารี Python ไม่สำเร็จ" \
    "มักเกิดจากอินเทอร์เน็ตหลุดหรือช้าระหว่างดาวน์โหลด หรือดิสก์เต็ม (ตอนนี้ว่าง $(free_gb "$DIR") GB) ดูรายละเอียดในข้อความภาษาอังกฤษด้านบน" \
    "ตรวจว่าเครื่องต่ออินเทอร์เน็ตอยู่" \
    "ตรวจว่าดิสก์ว่างอย่างน้อย 10 GB"
printf '%s\n' "$reqs" >"$DIR/.venv/karaoke-set.txt"
ok "ติดตั้งไลบรารีแล้ว"

# ---- 5. The karaoke command ----------------------------------------------------------
step 5 "ตั้งคำสั่ง karaoke"
mkdir -p "$BIN"
chmod +x "$DIR/scripts/karaoke"
ln -sfn "$DIR/scripts/karaoke" "$BIN/karaoke"
local reopen=""
case ":$PATH:" in
  *":$BIN:"*) ;;
  *)
    local rc="$HOME/.profile"
    case "${SHELL:-}" in
      */zsh) rc="$HOME/.zshrc" ;;
      */bash) rc="$HOME/.bashrc" ;;
    esac
    if ! grep -qs '.local/bin' "$rc"; then
      printf '\n# karaoke command\nexport PATH="$HOME/.local/bin:$PATH"\n' >> "$rc"
    fi
    reopen=1
    ;;
esac
ok "ใช้คำสั่ง karaoke ได้จากทุกโฟลเดอร์"

printf '\n%s%s\n ติดตั้งเสร็จแล้ว\n%s%s\n' "$GREEN" "$LINE" "$LINE" "$OFF"
printf ' ขั้นต่อไป:\n'
local n=1
if [ -n "$reopen" ]; then
  printf '   %s. ปิด Terminal นี้ แล้วเปิดใหม่\n' "$n"; n=$((n + 1))
fi
printf '   %s. พิมพ์  karaoke  แล้วกด Enter เพื่อเปิดระบบ\n' "$n"; n=$((n + 1))
printf '      (ตั้งรหัส PIN เอง:  KARAOKE_ADMIN_PIN=123456 karaoke)\n'
if [ "$(uname -s)" = "Darwin" ]; then
  printf '   %s. ครั้งแรก macOS จะถามว่าให้ Python รับการเชื่อมต่อจากเครือข่ายไหม ให้กด Allow\n' "$n"
  printf '      ไม่อย่างนั้นมือถือจะเข้าไม่ได้\n'
  n=$((n + 1))
fi
printf '   %s. เปิดลิงก์ที่ขึ้นบนจอใน Chrome: หน้าเวที หน้าควบคุม (ใส่ PIN) และ QR ให้แขก\n\n' "$n"
printf ' ปิดระบบ: karaoke stop   อัปเดต: สั่งคำสั่งติดตั้งนี้อีกครั้ง\n'
trap - ERR
return 0
}

main "$@"
