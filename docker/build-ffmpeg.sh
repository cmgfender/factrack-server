#!/bin/sh
# A small ffmpeg and ffprobe for the image: they read what is inside a video and its subtitles, and make a poster
# smaller. Nothing else: no video is ever converted. Two files that start at once, in place of 200 libraries that are
# most of the image and take a slow machine a quarter of a second to load, several times for each title.
#   build-ffmpeg.sh SOURCE DEST [amd64|arm64]
set -eu
src=$1 dest=$2 arch=${3:-$(dpkg --print-architecture)}
cross="" strip=strip
if [ "$arch" != "$(dpkg --print-architecture)" ]; then
  case "$arch" in
    arm64) cpu=aarch64 tool=aarch64-linux-gnu- ;;
    amd64) cpu=x86_64 tool=x86_64-linux-gnu- ;;
    *) echo "Not a kind of machine the image is made for: $arch" >&2; exit 1 ;;
  esac
  cross="--enable-cross-compile --target-os=linux --arch=$cpu --cross-prefix=$tool" strip=${tool}strip
fi
cd "$src"
# Every container and every built-in decoder stays: ffprobe needs one to describe a track, and without it reads
# megabytes of each file looking for what it can't find.
# shellcheck disable=SC2086
./configure $cross --disable-autodetect --enable-zlib --disable-doc --disable-debug --disable-network --disable-devices \
  --disable-hwaccels --disable-ffplay --disable-x86asm --enable-small \
  --disable-encoders --enable-encoder=subrip,srt,ass,mjpeg \
  --disable-muxers --enable-muxer=srt,image2pipe,mjpeg,null \
  --disable-filters --enable-filter=scale,format,null,anull,aformat,aresample,copy \
  --disable-protocols --enable-protocol=file,pipe
make -j"$(nproc)" ffmpeg ffprobe >/dev/null
$strip ffmpeg ffprobe
mkdir -p "$dest/bin" "$dest/share/doc/ffmpeg"
cp ffmpeg ffprobe "$dest/bin/"
# Its license, and which source it was made from, go along with it.
cp COPYING.LGPLv2.1 "$dest/share/doc/ffmpeg/"
version=$(dpkg-parsechangelog -S Version 2>/dev/null || cat RELEASE)
echo "FFmpeg $version, from Debian's source (https://sources.debian.org/src/ffmpeg/), built by docker/build-ffmpeg.sh in
https://github.com/cmgfender/factrack-server. No changes to the source." > "$dest/share/doc/ffmpeg/SOURCE"
