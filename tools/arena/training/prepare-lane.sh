#!/usr/bin/env bash
# Run in a MineBot git checkout on the training host.
set -euo pipefail
dest=${1:?new absolute lane directory}
revision=$(git rev-parse --verify "${2:-HEAD}^{commit}")
mb=${TRAIN_MB:-"$HOME/mb"}
here=$(cd "$(dirname "$0")" && pwd)
mkdir -m 700 "$dest"
files=(minebot minecraft tools assets pyproject.toml README.md LICENSE)
if git cat-file -e "$revision:THIRD_PARTY.md" 2>/dev/null; then
    files+=(THIRD_PARTY.md)
fi
git archive "$revision" "${files[@]}" | tar xf - -C "$dest"
# Evaluate another runtime with the same observer as the baseline.
mkdir -p "$dest/tools/arena/training" "$dest/tools/eval"
cp "$here/../../eval/common.py" "$dest/tools/eval/"
cp "$here"/*.py "$dest/tools/arena/training/"
body="$dest/minecraft/client/body"
version=$(awk -F'"' '/^def baritoneVersion =/ {print $2}' "$body/build.gradle")
mkdir -p "$body/build/baritone"
client=${TRAIN_CLIENT:-"$mb/pkg/client"}
cp "$client/baritone/baritone-fabric-$version."{jar,json} "$body/build/baritone/"
printf '%s\n' "$revision" > "$dest/BASE"
