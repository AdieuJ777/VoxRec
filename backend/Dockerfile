ARG PYTHON_IMAGE=python:3.11-slim

# 静态 FFmpeg：避免在构建期依赖 apt / Debian 源
FROM ${PYTHON_IMAGE} AS ffmpeg

ARG FFMPEG_VERSION=7.0.2

RUN python -c "import urllib.request; urllib.request.urlretrieve('https://johnvansickle.com/ffmpeg/releases/ffmpeg-${FFMPEG_VERSION}-amd64-static.tar.xz', '/tmp/ffmpeg.tar.xz')" \
    && mkdir -p /opt/ffmpeg \
    && python -c "import tarfile; tarfile.open('/tmp/ffmpeg.tar.xz').extractall('/opt/ffmpeg')" \
    && cp /opt/ffmpeg/ffmpeg-*-amd64-static/ffmpeg /usr/local/bin/ffmpeg \
    && cp /opt/ffmpeg/ffmpeg-*-amd64-static/ffprobe /usr/local/bin/ffprobe \
    && chmod +x /usr/local/bin/ffmpeg /usr/local/bin/ffprobe


FROM ${PYTHON_IMAGE}

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    FFMPEG_PATH=/usr/local/bin/ffmpeg

COPY --from=ffmpeg /usr/local/bin/ffmpeg /usr/local/bin/ffmpeg
COPY --from=ffmpeg /usr/local/bin/ffprobe /usr/local/bin/ffprobe

WORKDIR /app

RUN pip install --no-cache-dir uv

COPY pyproject.toml uv.lock ./
COPY src ./src
COPY scripts ./scripts
RUN uv sync --frozen --no-dev

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=3)"

CMD ["uv", "run", "--frozen", "--no-dev", "uvicorn", "main:app", "--app-dir", "src", "--host", "0.0.0.0", "--port", "8000"]
