#!/usr/bin/env bash
# Usage: tools/levers/unit_gate.sh [-j N]
# Runs every tests/unit/test_*.py file in its own pytest process under nice -n 10,
# prints each failing file with its last output line, then a total; exits 1 on any failure.
# One file per process because tests/conftest.py refuses more than one file while a live
# run is up; -j N runs N files at once and is refused while a live run is up.
set -u
cd "$(dirname "$0")/../.." || exit 2
jobs=1
if [ "${1:-}" = "-j" ]; then jobs="${2:?-j needs a count}"; fi
python="${MINEBOT_PYTHON:-$HOME/MineBot/.venv/bin/python}"
if [ "$jobs" -gt 1 ] && grep -qsa real_server_session /proc/[0-9]*/cmdline; then
  echo "a live run is up (real_server_session): run without -j" >&2; exit 2
fi
out=$(mktemp -d); trap 'rm -rf "$out"' EXIT
start=$(date +%s)
run_one() {
  local file=$1 log="$2/$(basename "$1").log"
  if PYTHONDONTWRITEBYTECODE=1 nice -n 10 "$3" -m pytest -q -p no:cacheprovider "$file" >"$log" 2>&1; then
    rm -f "$log"
  fi
}
export -f run_one
ls tests/unit/test_*.py | xargs -P "$jobs" -I{} bash -c 'run_one "$1" "$2" "$3"' _ {} "$out" "$python"
total=$(ls tests/unit/test_*.py | wc -l)
failed=0
for log in "$out"/*.log; do
  [ -e "$log" ] || continue
  failed=$((failed + 1))
  echo "FAIL tests/unit/$(basename "$log" .log): $(grep -v '^\s*$' "$log" | tail -n 1)"
done
echo "$((total - failed))/$total files passed in $(( $(date +%s) - start )) s"
[ "$failed" -eq 0 ]
