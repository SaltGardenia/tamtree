#!/usr/bin/env sh
# Turn the README demo recording (e2e/readme-demo.spec.ts) into
# .github/assets/readme/demo.gif. Needs ffmpeg.
#
#   scripts/readme_gif.sh [path/to/video.webm]
set -eu

root=$(cd "$(dirname "$0")/.." && pwd)
# Newest recording wins, so mtime ordering is the point here, and the paths come
# from our own e2e output. find -printf is GNU-only, this script is POSIX sh.
# shellcheck disable=SC2012
src=${1:-$(ls -t "$root"/e2e/test-results/readme-demo-*/video.webm | head -1)}
out="$root/.github/assets/readme/demo.gif"
palette=$(mktemp -t readme-palette).png
trap 'rm -f "$palette"' EXIT

filters="fps=10,scale=900:-1:flags=lanczos"
ffmpeg -v error -y -i "$src" -vf "$filters,palettegen=stats_mode=diff" "$palette"
ffmpeg -v error -y -i "$src" -i "$palette" \
  -lavfi "$filters [x]; [x][1:v] paletteuse=dither=bayer:bayer_scale=5:diff_mode=rectangle" \
  -loop 0 "$out"

echo "wrote $out ($(du -h "$out" | cut -f1))"
