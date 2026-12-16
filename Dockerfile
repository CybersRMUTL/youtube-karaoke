FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/opt/venv/bin:$PATH" \
    HF_HOME=/app/.cache/huggingface \
    HF_HUB_DISABLE_TELEMETRY=1

WORKDIR /app

# ffmpeg, and Deno for YouTube's JS challenges (yt-dlp's preferred runtime; the nodejs
# Debian ships is older than the Node 22 yt-dlp needs, so it was silently unused).
RUN apt-get update && apt-get install -y --no-install-recommends \
    ffmpeg \
    ca-certificates \
  && rm -rf /var/lib/apt/lists/*
COPY --from=denoland/deno:bin /deno /usr/local/bin/deno

RUN python3 -m venv /opt/venv

# requirements-nvidia.txt for an Nvidia GPU (docker-compose.nvidia.yml sets it).
ARG REQUIREMENTS=requirements.txt
COPY requirements.txt requirements-nvidia.txt ./
RUN pip install --no-cache-dir -r ${REQUIREMENTS}

COPY app ./app
COPY static ./static
COPY pyproject.toml ./
COPY docker-entrypoint.sh ./

RUN chmod +x /app/docker-entrypoint.sh \
  && useradd -m -u 1000 karaoke \
  && mkdir -p /app/.cache \
  && chown -R karaoke:karaoke /app /opt/venv

USER karaoke

EXPOSE 8000 8443

ENTRYPOINT ["/app/docker-entrypoint.sh"]
CMD ["python", "-m", "app.serve", "--host", "0.0.0.0", "--port", "8000", "--https-port", "8443"]
