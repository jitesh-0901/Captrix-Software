FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

RUN apt-get update \
    && apt-get install -y --no-install-recommends tesseract-ocr libgomp1 \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --system --gid 10001 captrix \
    && useradd --system --uid 10001 --gid captrix --home-dir /app captrix

WORKDIR /app
COPY requirements.txt ./requirements.txt
RUN python -m pip install --upgrade pip \
    && python -m pip install -r requirements.txt

COPY --chown=captrix:captrix . .
RUN mkdir -p /srv/captrix/media /srv/captrix/staticfiles \
    && chown -R captrix:captrix /srv/captrix

USER captrix
EXPOSE 8000
CMD ["gunicorn", "config.wsgi:application", "--bind=0.0.0.0:8000", "--workers=2", "--worker-class=gthread", "--threads=2", "--timeout=180", "--graceful-timeout=30", "--access-logfile=-", "--error-logfile=-"]
