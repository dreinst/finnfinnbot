FROM python:3.12-slim-trixie
ENV PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 OMP_NUM_THREADS=1 PORT=8080 DB_PATH=/data/finnfinn.db \
    HF_HOME=/opt/hf HF_HUB_DISABLE_TELEMETRY=1
RUN apt-get update && apt-get install -y --no-install-recommends libgl1 libglib2.0-0t64 && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.txt constraints.txt .
# Model OCR dan model suara (faster-whisper small, int8) dimuat sekali saat build, supaya server tidak mengunduh apa pun.
RUN pip install -r requirements.txt -c constraints.txt && python -c "from rapidocr import RapidOCR; RapidOCR()" \
 && python -c "from faster_whisper import WhisperModel; WhisperModel('small', device='cpu', compute_type='int8')" \
 && chmod -R a+rX /opt/hf
ENV HF_HUB_OFFLINE=1
COPY finnfinn/ finnfinn/
COPY web/ web/
RUN useradd -r -u 10001 finn && mkdir -p /data && chown finn:finn /data
USER finn
VOLUME /data
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s \
  CMD python -c "import urllib.request as u,sys; sys.exit(0 if u.urlopen('http://127.0.0.1:8080/healthz',timeout=4).status==200 else 1)"
CMD ["python","-m","finnfinn"]
