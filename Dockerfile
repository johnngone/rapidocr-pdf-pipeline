# syntax=docker/dockerfile:1
FROM python:3.12-slim-bookworm AS base
ENV PIP_DISABLE_PIP_VERSION_CHECK=1 PIP_NO_CACHE_DIR=1
RUN apt-get update && apt-get install -y --no-install-recommends libgomp1 libglib2.0-0 gosu tini p7zip-full jbig2dec && rm -rf /var/lib/apt/lists/*
RUN jbig2dec --version
RUN groupadd -g 1000 app && useradd -u 1000 -g app -M -d /data app
WORKDIR /app

FROM base AS cpu
COPY requirements/cpu.txt requirements/cpu.txt
RUN python -m venv /opt/cpu && /opt/cpu/bin/pip install -r requirements/cpu.txt
RUN /opt/cpu/bin/python -c "from PIL import features; assert features.check('jpg_2000'), 'JPEG2000 support required'"

FROM base AS gpu
COPY requirements/gpu.txt requirements/gpu.txt
RUN python -m venv /opt/gpu && /opt/gpu/bin/pip install -r requirements/gpu.txt

FROM base AS models
COPY src/folderocr/models/manifest.json src/folderocr/models/manifest.json
COPY tools/prepare_models.py tools/prepare_models.py
RUN python tools/prepare_models.py --destination /opt/models

FROM cpu AS application
COPY pyproject.toml LICENSE THIRD_PARTY_NOTICES.md ./
COPY src/ src/
RUN /opt/cpu/bin/pip install --no-deps .
COPY docker/entrypoint.sh /usr/local/bin/entrypoint
RUN chmod 755 /usr/local/bin/entrypoint

FROM application AS runtime
RUN apt-get update && apt-get install -y --no-install-recommends libopenjp2-tools && rm -rf /var/lib/apt/lists/*
COPY --link --from=gpu /opt/gpu /opt/gpu
COPY --link --from=models /opt/models /opt/models
ARG VERSION=0.6.0
ARG REVISION=unknown
LABEL org.opencontainers.image.title="RapidOCR PDF Pipeline" \
      org.opencontainers.image.source="https://github.com/johnngone/rapidocr-pdf-pipeline" \
      org.opencontainers.image.licenses="AGPL-3.0-or-later" \
      org.opencontainers.image.version=$VERSION \
      org.opencontainers.image.revision=$REVISION
ENV PATH=/opt/cpu/bin:$PATH PYTHONPATH=/app/src PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    FOLDER_OCR_MODELS=/opt/models FOLDER_OCR_CPU_PYTHON=/opt/cpu/bin/python FOLDER_OCR_GPU_PYTHON=/opt/gpu/bin/python \
    FOLDER_OCR_GPU_LIBS=/opt/gpu/lib/python3.12/site-packages/nvidia \
    PUID=99 PGID=100 TZ=UTC UMASK=0002 NVIDIA_VISIBLE_DEVICES=void NVIDIA_DRIVER_CAPABILITIES=compute,utility
EXPOSE 8080
VOLUME ["/input", "/output", "/originals", "/data"]
HEALTHCHECK --interval=30s --timeout=10s --start-period=120s CMD ["/opt/cpu/bin/python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/healthz',timeout=8)"]
ENTRYPOINT ["/usr/bin/tini", "--", "/usr/local/bin/entrypoint"]
CMD ["folder-ocr", "--host", "0.0.0.0", "--port", "8080"]
