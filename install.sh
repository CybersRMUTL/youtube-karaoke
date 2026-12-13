#!/usr/bin/env bash
# YouTube Karaoke: install (or update) on macOS or Linux with one command:
#
#   curl -fsSL https://raw.githubusercontent.com/CybersRMUTL/youtube-karaoke/main/install.sh | bash
#
# What it does, each step skipped when already done:
#   1. installs git, Python 3.11+, ffmpeg and Node.js (Homebrew on macOS; apt, dnf or
#      pacman on Linux, which ask for your password)
#   2. downloads the project to ~/youtube-karaoke (KARAOKE_DIR=... to choose), or updates it
#   3. makes its Python environment (.venv) and installs the libraries; Nvidia GPU found on
#      Linux -> requirements-nvidia.txt
#   4. puts the `karaoke` command in ~/.local/bin and adds that folder to PATH
# Run it again any time to update.
set -euo pipefail

REPO_URL="${KARAOKE_REPO:-https://github.com/CybersRMUTL/youtube-karaoke.git}"
DIR="${KARAOKE_DIR:-$HOME/youtube-karaoke}"
BIN="$HOME/.local/bin"

say() { printf '\n\033[1;35m==> %s\033[0m\n' "$*"; }
die() { printf '\n\033[1;31mติดตั้งไม่สำเร็จ: %s\033[0m\n' "$*" >&2; exit 1; }
have() { command -v "$1" >/dev/null 2>&1; }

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

install_tools_macos() {
  if ! have brew; then
    for b in /opt/homebrew/bin/brew /usr/local/bin/brew; do
      [ -x "$b" ] && eval "$("$b" shellenv)" && break
    done
  fi
  if ! have brew; then
    say "ติดตั้ง Homebrew (ตัวติดตั้งโปรแกรมของ Mac จะถามรหัสผ่านเครื่อง)"
    /bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)" </dev/tty
    for b in /opt/homebrew/bin/brew /usr/local/bin/brew; do
      [ -x "$b" ] && eval "$("$b" shellenv)" && break
    done
    have brew || die "ไม่พบ Homebrew หลังติดตั้ง เปิด Terminal ใหม่แล้วสั่งอีกครั้ง"
  fi
  local want=()
  have git || want+=(git)
  find_python >/dev/null || want+=(python@3.13)
  have ffmpeg || want+=(ffmpeg)
  have node || want+=(node)
  if [ ${#want[@]} -gt 0 ]; then
    say "ติดตั้ง ${want[*]}"
    brew install "${want[@]}"
  fi
}

install_tools_linux() {
  local want=()
  have git || want+=(git)
  find_python >/dev/null || want+=(python)
  have ffmpeg || want+=(ffmpeg)
  have node || want+=(node)
  # The venv module is a separate package on Debian/Ubuntu.
  if have apt-get; then
    local py
    py="$(find_python || true)"
    if [ -n "$py" ] && ! "$py" -c 'import ensurepip' 2>/dev/null; then
      want+=(venv)
    fi
  fi
  [ ${#want[@]} -eq 0 ] && return 0
  local sudo=""
  [ "$(id -u)" -ne 0 ] && sudo="sudo"
  say "ติดตั้ง ${want[*]} (จะถามรหัสผ่าน)"
  if have apt-get; then
    $sudo apt-get update
    $sudo apt-get install -y git python3 python3-venv python3-pip ffmpeg nodejs
  elif have dnf; then
    $sudo dnf install -y git python3 python3-pip ffmpeg nodejs
  elif have pacman; then
    $sudo pacman -Sy --needed --noconfirm git python python-pip ffmpeg nodejs
  else
    die "ไม่รู้จักตัวติดตั้งโปรแกรมของเครื่องนี้ ติดตั้ง git, Python 3.11+, ffmpeg และ Node.js เองแล้วสั่งอีกครั้ง"
  fi
}

# Everything below runs inside main, called on the last line: with `curl ... | bash` the
# whole script is read before anything runs, so no step can swallow the rest of it.
main() {
case "$(uname -s)" in
  Darwin)
    [ "$(uname -m)" = "arm64" ] || echo "คำเตือน: Mac รุ่น Intel ใช้ได้ แต่ AI แยกเสียงจะช้ากว่า Apple Silicon มาก"
    install_tools_macos
    ;;
  Linux) install_tools_linux ;;
  *) die "สคริปต์นี้สำหรับ macOS และ Linux บน Windows ใช้ install.ps1 (ดู README)" ;;
esac

PY="$(find_python)" || die "ไม่พบ Python 3.11 ขึ้นไป"
have ffmpeg || die "ไม่พบ ffmpeg"
have node || die "ไม่พบ Node.js"

if [ -d "$DIR/.git" ]; then
  say "อัปเดตโปรเจกต์ใน $DIR"
  git -C "$DIR" pull --ff-only || die "อัปเดตไม่ได้ ในโฟลเดอร์มีไฟล์ที่แก้ไว้ (ดูด้วย git -C \"$DIR\" status)"
elif [ -e "$DIR" ]; then
  die "$DIR มีอยู่แล้วแต่ไม่ใช่โปรเจกต์นี้ ย้ายออกก่อน หรือเลือกที่อื่นด้วย KARAOKE_DIR=..."
else
  say "ดาวน์โหลดโปรเจกต์ไปที่ $DIR"
  git clone "$REPO_URL" "$DIR"
fi

reqs="requirements.txt"
if [ "$(uname -s)" = "Linux" ] && have nvidia-smi && nvidia-smi >/dev/null 2>&1; then
  reqs="requirements-nvidia.txt"
fi

if [ ! -x "$DIR/.venv/bin/python" ]; then
  say "สร้าง Python environment ($("$PY" --version))"
  "$PY" -m venv "$DIR/.venv"
fi
say "ติดตั้งไลบรารีจาก $reqs (ครั้งแรกใช้เวลาหลายนาที)"
"$DIR/.venv/bin/python" -m pip install --upgrade pip --quiet
"$DIR/.venv/bin/python" -m pip install -r "$DIR/$reqs"

say "ติดตั้งคำสั่ง karaoke"
mkdir -p "$BIN"
chmod +x "$DIR/scripts/karaoke"
ln -sfn "$DIR/scripts/karaoke" "$BIN/karaoke"

path_note=""
case ":$PATH:" in
  *":$BIN:"*) ;;
  *)
    rc="$HOME/.profile"
    case "${SHELL:-}" in
      */zsh) rc="$HOME/.zshrc" ;;
      */bash) rc="$HOME/.bashrc" ;;
    esac
    if ! grep -qs '.local/bin' "$rc"; then
      printf '\n# karaoke command\nexport PATH="$HOME/.local/bin:$PATH"\n' >> "$rc"
    fi
    path_note="เปิด Terminal ใหม่ 1 ครั้ง (หรือสั่ง: source $rc) แล้วจึงใช้คำสั่ง karaoke"
    ;;
esac

say "เสร็จแล้ว"
cat <<EOF
  เปิดระบบ:   karaoke
  ตั้ง PIN:    KARAOKE_ADMIN_PIN=123456 karaoke
  หยุดระบบ:   karaoke stop
  อัปเดต:     สั่งคำสั่งติดตั้งเดิมอีกครั้ง
EOF
[ -n "$path_note" ] && printf '\n  %s\n' "$path_note"
return 0
}

main "$@"
