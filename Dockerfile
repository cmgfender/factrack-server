FROM python:3.12-slim

# tzdata: the scheduled check runs at an hour "by the server's clock". Unraid passes its own time zone in TZ;
# without the zone files Python ignores it and every schedule runs on UTC.

# upgrade: security fixes released since the base image was built (CI's image scan checks this)
RUN apt-get update \
 && apt-get upgrade -y \
 && apt-get install -y --no-install-recommends ffmpeg tzdata \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY pyproject.toml README.md constraints.txt ./
COPY factrack ./factrack
RUN pip install --no-cache-dir -c constraints.txt .

# The exact build (a v* tag, or main-<commit>), shown as the version: set by CI.
ARG FACTRACK_BUILD=""
ENV FACTRACK_BUILD=$FACTRACK_BUILD

COPY docker-entrypoint.sh /usr/local/bin/docker-entrypoint.sh

ENV FACTRACK_CONFIG=/config \
    PUID=99 \
    PGID=100 \
    FACTRACK_PORT=8642 \
    PYTHONUNBUFFERED=1
VOLUME ["/config"]
EXPOSE 8642
HEALTHCHECK --interval=60s --timeout=5s --start-period=30s CMD python -c "import os,urllib.request; urllib.request.urlopen('http://127.0.0.1:%s/healthz' % (os.environ.get('FACTRACK_PORT', '').strip() or '8642'), timeout=4)" || exit 1
ENTRYPOINT ["docker-entrypoint.sh"]
CMD ["python", "-m", "factrack.web.app"]
