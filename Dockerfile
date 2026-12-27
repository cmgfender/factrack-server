# A small ffmpeg made for this image (see the script), from Debian's own source so its security fixes come along. Built
# on the machine doing the build for the one it's for: emulating another processor makes this take an hour.
FROM --platform=$BUILDPLATFORM python:3.12-slim AS ffmpeg
ARG TARGETARCH
COPY docker/build-ffmpeg.sh /usr/local/bin/
RUN set -e; \
    sed -i 's/^Types: deb$/Types: deb deb-src/' /etc/apt/sources.list.d/debian.sources; \
    here=$(dpkg --print-architecture); for_=${TARGETARCH:-$here}; \
    if [ "$for_" = "$here" ]; then tools=zlib1g-dev; else \
      dpkg --add-architecture "$for_"; tools="crossbuild-essential-$for_ zlib1g-dev:$for_"; fi; \
    apt-get update; apt-get install -y --no-install-recommends dpkg-dev make gcc libc6-dev $tools; \
    mkdir /src; cd /src; apt-get source ffmpeg; \
    build-ffmpeg.sh /src/ffmpeg-*/ /out "$for_"

FROM python:3.12-slim

# tzdata: the scheduled check runs at an hour "by the server's clock". Unraid passes its own time zone in TZ;
# without the zone files Python ignores it and every schedule runs on UTC.

# upgrade: security fixes released since the base image was built (CI's image scan checks this)
RUN apt-get update \
 && apt-get upgrade -y \
 && apt-get install -y --no-install-recommends tzdata zlib1g \
 && rm -rf /var/lib/apt/lists/*
COPY --from=ffmpeg /out/ /usr/local/

# Installed, not run from a copy of the source: installing also compiles it. A copy in /app was compiled again at every
# start, since the user it runs as can't save the result there.
# pip goes afterwards: nothing here uses it, and security scanners list its problems as this image's.
RUN --mount=type=bind,target=/src,rw pip install --no-cache-dir -c /src/constraints.txt /src && pip uninstall -y pip
WORKDIR /app

# The exact build (a v* tag, or main-<commit>), shown as the version: set by CI.
ARG FACTRACK_BUILD=""
ENV FACTRACK_BUILD=$FACTRACK_BUILD

COPY docker-entrypoint.sh /usr/local/bin/docker-entrypoint.sh

ENV FACTRACK_CONFIG=/config \
    PUID=99 \
    PGID=100 \
    FACTRACK_PORT=8642 \
    PYTHONUNBUFFERED=1 \
    MALLOC_ARENA_MAX=2
VOLUME ["/config"]
EXPOSE 8642
# (by the shell: starting Python for this every minute was most of what an idle server used)
HEALTHCHECK --interval=60s --timeout=5s --start-period=30s CMD ["bash", "-c", "exec 3<>/dev/tcp/127.0.0.1/${FACTRACK_PORT:-8642} && printf 'GET /healthz HTTP/1.0\\r\\n\\r\\n' >&3 && read -r _ code _ <&3 && [ \"$code\" = 200 ]"]
ENTRYPOINT ["docker-entrypoint.sh"]
CMD ["python", "-m", "factrack.web.app"]
