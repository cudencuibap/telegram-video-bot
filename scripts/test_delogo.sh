#!/usr/bin/env sh
set -eu

if [ "$#" -lt 5 ]; then
  echo "Usage: scripts/test_delogo.sh INPUT.mp4 X Y WIDTH HEIGHT"
  exit 2
fi

input="$1"
x="$2"
y="$3"
w="$4"
h="$5"
output="${input%.*}.delogo-test.mp4"

ffmpeg -y \
  -i "$input" \
  -map 0:v:0 \
  -map 0:a? \
  -map_metadata -1 \
  -map_chapters -1 \
  -sn \
  -dn \
  -vf "delogo=x=${x}:y=${y}:w=${w}:h=${h}:show=0,setsar=1" \
  -c:v libx264 \
  -preset fast \
  -crf 23 \
  -pix_fmt yuv420p \
  -c:a aac \
  -b:a 128k \
  -movflags +faststart \
  "$output"

ffprobe -v error -select_streams v:0 -show_entries stream=codec_name,width,height,pix_fmt -of default=nw=1 "$output"
