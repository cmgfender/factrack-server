FROM python:3.12-slim

RUN apt-get update \
 && apt-get install -y --no-install-recommends ffmpeg \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY pyproject.toml README.md constraints.txt ./
COPY factrack ./factrack
RUN pip install --no-cache-dir -c constraints.txt .

COPY docker-entrypoint.sh /usr/local/bin/docker-entrypoint.sh

ENV FACTRACK_CONFIG=/config \
    PUID=99 \
    PGID=100 \
    FACTRACK_PORT=8642 \
    PYTHONUNBUFFERED=1
VOLUME ["/config"]
EXPOSE 8642
HEALTHCHECK --interval=60s --timeout=5s CMD python -c "import urllib.request,sys; urllib.request.urlopen('http://127.0.0.1:8642/healthz')" || exit 1
ENTRYPOINT ["docker-entrypoint.sh"]
CMD ["python", "-m", "factrack.web.app"]
