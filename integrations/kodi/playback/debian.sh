#!/bin/bash
# Exercise the very same pair of ZIP files with each distribution's Kodi and Python.
set -euo pipefail
suite=$1
case "$suite" in
  bookworm|trixie) ;;
  *) exit 2 ;;
esac
mkdir -p "integrations/kodi/playback/results/$suite"
docker run --rm -v "$PWD/integrations/kodi:/input:ro" \
  -v "$RUNNER_TEMP/previous.zip:/previous.zip:ro" \
  -v "$PWD/integrations/kodi/playback/results/$suite:/output" \
  "debian:$suite-slim" bash -eu -c '
    export DEBIAN_FRONTEND=noninteractive
    apt-get -o Acquire::Retries=2 update -qq
    apt-get -o Acquire::Retries=2 install -y --no-install-recommends \
      kodi libgl1-mesa-dri xvfb xauth xdotool pulseaudio pulseaudio-utils python3 python3-pil ffmpeg tesseract-ocr tesseract-ocr-eng >/dev/null
    useradd --create-home kodi-test
    cd /home/kodi-test
    mkdir playback
    cp /input/service.factrack-*.zip .
    cp /input/playback/{check,driver,upgrade}.py playback/
    chown kodi-test playback
    trap "cp -R playback/results/. /output/" EXIT
    runuser -u kodi-test -- bash -eu -c "
      pulseaudio --start --exit-idle-time=-1
      export PULSE_SERVER=\$(pactl info | sed -n \"s/^Server String: //p\")
      export PULSE_COOKIE=\$HOME/.config/pulse/cookie
      xvfb-run -a -s \"-screen 0 1280x720x24\" python3 playback/upgrade.py /previous.zip
    "
  '
