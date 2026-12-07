FROM python:3.12-slim

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends git \
    && rm -rf /var/lib/apt/lists/*

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    MI_RECOVERY_HOME=/data \
    MI_RECOVERY_HOST=0.0.0.0 \
    MI_RECOVERY_PORT=8789

COPY pyproject.toml README.md ./
COPY mi_recovery ./mi_recovery
RUN pip install --no-cache-dir .

VOLUME ["/data"]
EXPOSE 8789

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8789/api/health').status==200 else 1)"

CMD ["mi-recovery", "serve", "--host", "0.0.0.0", "--port", "8789"]
