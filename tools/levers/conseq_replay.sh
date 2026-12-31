#!/usr/bin/env bash
# Replay the options' consequence words on frames recorded with exposure facts: the same frame compiled with the
# tree before (BASE) and the tree after (CAND), the frames whose text changed asked of the hosted scorer, old text
# and new text, and the answers compared with the live one.
#
#   MINEBOT_DECISION_URL=... MINEBOT_DECISION_API_KEY_FILE=... \
#     tools/levers/conseq_replay.sh RUN_NAME TRACE.jsonl BASE_TREE [CAND_TREE] [OUT_DIR]
#
# Old traces carry no exposure facts and judge nothing here: harvest from a run on the candidate code.
# At most 4 requests are in flight. A failing step stops the script; run it again to resume the ask step.
set -euo pipefail

run=${1:?run name}
trace=${2:?trace jsonl of a run on the candidate code}
base=${3:?tree of the code before the change (a worktree)}
cand=${4:-$(cd "$(dirname "$0")/../.." && pwd)}
out=${5:-/tmp/conseq-replay-$run}
: "${MINEBOT_DECISION_URL:?the scorer's url}"
: "${MINEBOT_DECISION_API_KEY_FILE:?the file holding the scorer's bearer key}"

gate="$cand/tools/decision_replay/gate.py"
python=${PYTHON:-$cand/.venv/bin/python}
[ -x "$python" ] || python=python3
mkdir -p "$out/corpus"

nice -n 19 "$python" "$gate" harvest --run "$run" "$trace" --out "$out/corpus/$run.jsonl" --tree "$cand"
nice -n 19 "$python" "$gate" recompile --tree "$base" "$out/corpus/$run.jsonl" --out "$out/base.jsonl" --annotate
nice -n 19 "$python" "$gate" recompile --tree "$cand" "$out/corpus/$run.jsonl" --out "$out/cand.jsonl" --base "$out/base.jsonl"
nice -n 19 "$python" "$gate" ask "$out/cand.jsonl" --out "$out/cand-answers.jsonl" --concurrency 4 --tree "$cand"
"$python" "$gate" report "$out/cand.jsonl" "$out/cand-answers.jsonl" | tee "$out/report.txt"
