#!/bin/sh
set -e

if [ "${AUTO_UPDATE_YTDLP:-false}" = "true" ] || [ "${AUTO_UPDATE_YTDLP:-0}" = "1" ]; then
  echo "[entrypoint] AUTO_UPDATE_YTDLP enabled — updating yt-dlp (15s timeout)..."
  if timeout 15 pip install --no-cache-dir --disable-pip-version-check --timeout 8 -U "yt-dlp[default]"; then
    echo "[entrypoint] yt-dlp version: $(yt-dlp --version)"
  else
    echo "[entrypoint] yt-dlp update skipped (offline or timed out); starting server anyway."
  fi
fi

exec "$@"
