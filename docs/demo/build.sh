#!/usr/bin/env bash
# Edits the scenes recorded by record.js into docs/demo.gif: a caption bar
# above each scene, the mascot sliding in, bobbing and blinking, crossfades between
# scenes, then a palette-optimised GIF. Needs ffmpeg with drawtext.
#
#   docs/demo/build.sh <out_dir>      (the same directory given to record.js)
set -euo pipefail

OUT=$(realpath "${1:-demo-build}")
HERE=$(cd "$(dirname "$0")" && pwd)
GIF="$HERE/../demo.gif"
FONT=$(fc-match -f '%{file}' 'DejaVu Sans:bold')
FADE=0.4

declare -A CAPTION=(
    [before]='BEFORE  ·  stock Odoo demo database'
    [install]='INSTALL  ·  add odoo-pos-dev-demo/addons'
    [after]='AFTER  ·  same shop, set up for testing'
    [restaurant]='AFTER  ·  restaurant, printers and self-order'
)
SCENES=(before install after restaurant)

for scene in "${SCENES[@]}"; do
    # Slide in from the right over 0.4 s, bob gently, blink for 0.15 s every 2.5 s.
    x="W-w-16+max(0\,(0.4-t)/0.4)*w"
    y="H-h-6+5*sin(2*PI*t*1.2)"
    ffmpeg -loglevel error -y \
        -f concat -safe 0 -i "$OUT/$scene/frames.txt" \
        -loop 1 -i "$OUT/mascot/${scene}_0.png" \
        -loop 1 -i "$OUT/mascot/${scene}_1.png" \
        -filter_complex "
            [0]fps=15,scale=1280:720,pad=1280:772:0:52:color=0x2b1d33,format=rgba,
               drawtext=fontfile=$FONT:text='${CAPTION[$scene]}':fontcolor=white:fontsize=26:x=24:y=13[v];
            [1]scale=380:-1[m0]; [2]scale=380:-1[m1];
            [v][m0]overlay=x='$x':y='$y':shortest=1:enable='lt(mod(t\,2.5)\,2.35)'[a];
            [a][m1]overlay=x='$x':y='$y':shortest=1:enable='gte(mod(t\,2.5)\,2.35)',format=yuv420p" \
        -c:v libx264 -crf 16 -preset veryfast "$OUT/$scene.mp4"
done

# Crossfade the scenes together.
inputs=() ; filter='' ; prev='[0:v]' ; offset=0
for i in "${!SCENES[@]}"; do
    inputs+=(-i "$OUT/${SCENES[$i]}.mp4")
    [ "$i" -eq 0 ] && continue
    length=$(ffprobe -v error -show_entries format=duration -of csv=p=0 "$OUT/${SCENES[$((i - 1))]}.mp4")
    offset=$(echo "$offset + $length - $FADE" | bc)
    filter+="${prev}[$i:v]xfade=transition=fade:duration=$FADE:offset=$offset[x$i];"
    prev="[x$i]"
done
ffmpeg -loglevel error -y "${inputs[@]}" -filter_complex "${filter%;}" -map "$prev" \
    -c:v libx264 -crf 16 -preset veryfast "$OUT/demo.mp4"

ffmpeg -loglevel error -y -i "$OUT/demo.mp4" -vf \
    "fps=10,scale=960:-1:flags=lanczos,split[a][b];[a]palettegen=stats_mode=diff[p];[b][p]paletteuse=dither=bayer:bayer_scale=4:diff_mode=rectangle" \
    -loop 0 "$GIF"
echo "wrote $GIF ($(du -h "$GIF" | cut -f1), $(ffprobe -v error -show_entries format=duration -of csv=p=0 "$OUT/demo.mp4")s)"
