#!/bin/sh
# Build the static, audio-only ffmpeg that /transcribe uses to normalize uploads.
#
# Runs inside an Alpine build stage of Dockerfile.parakeet and Dockerfile.whisper
# and leaves the binary at /out/ffmpeg. The full static build is 135 MB with
# 368 demuxers and network protocols; this one is about 3.4 MB and decodes only
# what the endpoint accepts (WAV, MP3, M4A/AAC/ALAC, FLAC, OGG/Vorbis/Opus,
# WebM/Matroska), from local files only. No playlist demuxer (hls, concat) and
# no network protocol is compiled in, so a crafted upload cannot reach them.
# Decoded PCM is byte-identical to the full build's for every accepted format.
set -eu
VERSION=${1:?usage: build_ffmpeg_audio.sh <ffmpeg-version>}

apk add --no-cache build-base nasm curl xz >/dev/null
mkdir -p /src /out
cd /src
curl -fsSL "https://ffmpeg.org/releases/ffmpeg-${VERSION}.tar.xz" | tar -xJ --strip-components=1
./configure \
  --enable-static --disable-shared \
  --extra-cflags="-static -O2" --extra-ldflags="-static" --pkg-config-flags="--static" \
  --disable-everything --disable-autodetect --disable-network --disable-doc \
  --disable-ffplay --disable-ffprobe --disable-debug --disable-avdevice --disable-swscale \
  --enable-protocol=file,pipe \
  --enable-demuxer=wav,w64,mp3,mov,flac,ogg,matroska,aac \
  --enable-decoder=pcm_s16le,pcm_s24le,pcm_s32le,pcm_f32le,pcm_f64le,pcm_u8,pcm_mulaw,pcm_alaw,mp3,mp3float,aac,aac_fixed,alac,flac,vorbis,opus \
  --enable-parser=mpegaudio,aac,flac,vorbis,opus \
  --enable-muxer=wav --enable-encoder=pcm_s16le \
  --enable-filter=aresample,aformat,anull,atrim \
  --enable-swresample >/dev/null
make -j"$(nproc)" >/dev/null
strip -o /out/ffmpeg ffmpeg
