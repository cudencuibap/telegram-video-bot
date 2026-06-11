#!/usr/bin/env sh
set -eu

if [ "$#" -lt 1 ]; then
  echo "Usage: scripts/test_clean.sh URL"
  exit 2
fi

mkdir -p downloads

yt-dlp \
  --no-playlist \
  --no-part \
  --restrict-filenames \
  --trim-filenames 180 \
  --no-write-subs \
  --no-write-auto-subs \
  --no-embed-subs \
  --no-embed-metadata \
  --no-embed-thumbnail \
  --no-write-thumbnail \
  --remove-chapters ".*" \
  -f "bv*[ext=mp4][vcodec^=avc1]+ba[ext=m4a][acodec^=mp4a]/bv*[vcodec^=avc1]+ba[acodec^=mp4a]/b[ext=mp4][vcodec^=avc1]/b[ext=mp4]/best" \
  -S "codec:avc:m4a,ext:mp4:m4a,res,br" \
  --merge-output-format mp4 \
  --recode-video mp4 \
  --postprocessor-args "ffmpeg:-movflags +faststart -c:v libx264 -preset fast -crf 23 -pix_fmt yuv420p -c:a aac" \
  -o "downloads/test-clean.%(ext)s" \
  "$1"

ffprobe -v error -select_streams v:0 -show_entries stream=codec_name,width,height,pix_fmt -of default=nw=1 "downloads/test-clean.mp4"
