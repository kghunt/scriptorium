FROM python:3.12-slim

RUN apt-get update \
 && apt-get install -y --no-install-recommends rclone ca-certificates tzdata \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY app/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app/ .

ENV PROJECT_DIR=/project \
    BACKUP_DIR=/backups \
    RCLONE_CONFIG=/config/rclone/rclone.conf \
    HOME=/tmp \
    PYTHONUNBUFFERED=1

EXPOSE 8080
HEALTHCHECK --interval=60s --timeout=5s CMD python -c "import urllib.request;urllib.request.urlopen('http://127.0.0.1:8080/healthz')"
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8080"]
