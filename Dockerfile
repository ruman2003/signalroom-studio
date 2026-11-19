FROM python:3.12-slim-bookworm
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 STUDIO_DATA=/var/lib/signalroom
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg fonts-dejavu-core fonts-noto-core tesseract-ocr && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
ARG INSTALL_ASR=false
RUN if [ "$INSTALL_ASR" = true ]; then pip install --no-cache-dir faster-whisper==1.2.1; fi
RUN groupadd -g 10001 studio && useradd -u 10001 -g studio -M studio && install -d -o studio -g studio /var/lib/signalroom /run/studio-oauth
COPY studio studio
COPY fixtures/night-run.mp4 fixtures/night-run.mp4
COPY fixtures/benchmark.py fixtures/benchmark.py
USER studio
CMD ["python","-m","uvicorn","studio.server:app","--host","0.0.0.0","--port","8000","--no-access-log","--no-proxy-headers"]
