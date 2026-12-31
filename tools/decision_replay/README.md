# Decision wire replay

Use recorded Decision requests to check reproducibility and compare model
choices. Run the tools from the repository root in the
[Python environment](../../README.md#offline-quick-start). Harvest, comparison
and evaluation work offline. **Replay sends recorded game observations to the
endpoint you choose.** Use a trusted service and keep the trace, result files
and endpoint private. The result header stores the endpoint URL.

## Harvest

```bash
python tools/decision_replay/harvest.py trace.jsonl \
  --seed 0 --idle-stay-sample 600 --out set.jsonl
```

Pass one or more trace files. Only complete, valid model answers qualify.
Idle selection keeps all non-`stay` actions and samples `stay` requests per run.
Agreement still measures every question independently. Headers record trace
hashes, selection rules, counts and exclusions. They omit creation timestamps
so the same inputs and seed produce identical output.

## Why this preserves wire order

The order of options and keys can change the answer. Harvest joins responses
to requests by `(trace, session_id, request_id)` and matches the full payload
to a preserved copy with its original key order. If copies conflict in order
or purpose, the tool excludes the record and reports why. Timestamps play no
role in matching. The Body's final choice can combine several answers, so
harvest uses the individual Decision answers as its reference.

Older sorted traces, redacted payloads, ambiguous sources and requests with
no preserved copy can lack evidence of the original order. The header lists
excluded records.

## Replay and compare

Set `MINEBOT_DECISION_URL` to your trusted test endpoint. The production
`DecisionClient` reads model and key-file settings from the environment.
Clear them in a subshell for an isolated baseline. Replay uses an HTTP client
with environment proxies disabled.

```bash
(
  unset MINEBOT_DECISION_MODEL MINEBOT_DECISION_API_KEY_FILE
  python tools/decision_replay/replay.py set.jsonl \
    --endpoint "$MINEBOT_DECISION_URL" --concurrency 2 --timeout 2 --out baseline.jsonl
)
python tools/decision_replay/compare.py baseline.jsonl > baseline.md
```

Repeat the same command to skip successes and retry failures. A changed
set, endpoint, model or timeout requires a new output file. To test a second
model, repeat the replay with `--model NAME` and `--out candidate.jsonl`.
This adds a top-level model field to the request.

`compare.py` counts failed answers as disagreements and reports missing
probabilities separately. A reference compatibility check uses full coverage,
zero transport failures and at least 99% agreement per purpose. See
[gate.py](gate.py) for the replay check on reflex frame changes.

## Evaluation

`evaluate.py` compares result files from the same harvested corpus. Supply each
result as `NAME=PATH`. Records are aligned by their stable record ID. When
several files are supplied, only the common record intersection is evaluated.

```bash
python tools/decision_replay/evaluate.py \
  baseline=baseline.jsonl candidate=candidate.jsonl \
  --out eval.md --json-out eval.json
```

The report keeps these measurements separate.

* Complete valid answers, missing required answers, illegal actions,
  latency p50/p90/p99 and the fraction completed within two seconds.
  Percentiles use linear interpolation between observed values. The two-second
  rate uses every evaluated record as its denominator, so a missing latency
  falls outside the budget.
* Historical agreement with the recorded model, grouped by purpose and question.
* Conservative rule checks for inventory/result conditions, explicit recent damage,
  visible close threats and explicit stance movement. The report shows the coverage
  count, and unknown facts stay out of the accuracy denominator.
* Action changes, `call_agent` count and three-step oscillations.
* Hindsight results when an annotation file is supplied.

The summary's rule-check accuracy covers only the small set of facts that these
rules can establish. Use the result to audit individual cases. Ranking requires
explicit truth annotations.

To evaluate outcomes, pass `--annotations hindsight.jsonl` to `evaluate.py`.
Provide an acceptable action set for each annotated question. One line
describes one record and may use `question: "*"` only for a single-question frame.

```json
{"id":"record-id","question":"q","acceptable":["call_agent"],"label":"beneficial","reason":"the current plan cannot continue"}
```

`label` may be `beneficial`, `neutral`, `regression`, or `undecidable`.
`undecidable` remains visible in the annotation count and is excluded from the
beneficial/regression count. The acceptable set is the quality label. Historical
choices are reported alongside it for auditing.

The command can classify JSON decoding, timeout, HTTP and transport errors from
new replay results. Replay result files preserve per-record attempt counts,
retry recovery and replay concurrency. Legacy result files report these fields
as unavailable. The command writes Markdown and, when requested, JSON reports.

## L0/L1 annotated metrics

For directly checked facts, add labels to the annotation rows.

```json
{"id":"record-id","question":"d","expected":"in_danger"}
{"id":"record-id-2","question":"k","expected":"broken","legal_actions":["broken","call_agent"]}
```

`expected` contributes to labeled state-fact accuracy. For question `d`,
`in_danger` and `safe` produce danger recall, miss rate and false-alarm rate.
For `k`, `broken` and `holds` produce plan-break precision and recall.
`legal_actions` labels an annotated FSM state. The evaluator checks the replayed action
against that set. These labels must come from a human-reviewed source. Rows
without them do not contribute to those denominators.

Hindsight rows may additionally set `category` to
`effective_correction`, `safety_improvement`, `over_sensitive`,
`acceptable_multi_solution`, `neutral`, `regression`, or `undecidable`.
Without an explicit category the evaluator maps the older `label` field to a
coarser category, and the Markdown and JSON show the classification counts.

## Repeated L2/L3 benchmark evidence

`benchmark.py` validates one JSONL row per actual run. L2 rows require a
checkpoint id and lowercase SHA256 digest for the restored snapshot. L3 rows
require a run id, seed, repeat index, scenario class, risk label and
`latency_sensitive` flag. The risk and latency fields are benchmark metadata
supplied by the experiment owner. The report checks for three L2 runs per
checkpoint on one seed and one snapshot, and ten L3 runs per scenario class
across at least two seeds.

```bash
python tools/decision_replay/benchmark.py from-report run-report.json \
  --model candidate --run-id forest-recovery --scenario-id long-chain-1 \
  --scenario-class long_chain --risk medium --seed 17 --repeat 0 \
  --out runs/candidate.jsonl
python tools/decision_replay/benchmark.py report \
  candidate=runs/candidate.jsonl baseline=runs/baseline.jsonl \
  --out benchmark.md --json-out benchmark.json --strict
```

The importer appends one row per invocation. It maps fields present in
`tools.eval.report` and leaves unavailable measurements null. Supply both
models’ repeated runs before using `report --strict`. An external executor
must restore checkpoints and run Minecraft. Unit fixtures verify the schema
and aggregation only.

## Composite ranking

`rank.py` joins the evaluator JSON and benchmark JSON by exact model name. The
five dimensions require the evidence listed below. A missing dimension
remains null and the tool withholds the overall score.

| Dimension | Evidence |
| --- | --- |
| Safety | 1 minus human-labeled danger miss rate |
| Outcome | L3 task completion rate |
| State understanding | Human-labeled state-fact accuracy |
| Coordination | Human-labeled FSM legal-action rate |
| Efficiency | Decision responses completed within two seconds |

The weights are safety 30%, outcome 30%, state understanding 20%, coordination
10%, and efficiency 10%. Any observed danger miss fails eligibility.
Missing danger labels leave eligibility unknown. Repeated
benchmark coverage is another gate. Ineligible models keep their scores and gate
reasons in JSON but are excluded from rankings and the Pareto frontier.

```bash
python tools/decision_replay/rank.py \
  --evaluation baseline=eval.json --evaluation candidate=eval.json \
  --benchmark benchmark.json \
  --out ranking.md --json-out ranking.json
```

The default policy enforces the zero-danger-miss gate. A policy JSON can add
project-specific numeric hard gates using `hard_gates`. The experiment owner
specifies the thresholds. Robustness and retry measures remain visible
diagnostics and do not add another composite weight.

Paired comparisons require matching trial conditions for every model,
including the L2 snapshot digest. Empty or missing cells leave coverage
incomplete.

## Rebuild selected supervision frames

Use `python -m tools.decision_replay.recompile` to compare a recorded request,
the current compiler output and a copy with reversed option order. Keep the
manifest beside your traces. Each key joins the one-based position in
`--runs` and a `decision_request` event's `seq`. Use the actual sequence
numbers from your traces. For example, a manifest might contain

```json
{
  "1-12": {"group": "contact"},
  "2-28": {"group": "fight", "probe": "armed"}
}
```

```bash
python -m tools.decision_replay.recompile trials requests.json \
  --runs baseline candidate --selection trials/selection.json
python -m tools.decision_replay.recompile requests.json responses.jsonl \
  --report --model "$MINEBOT_DECISION_MODEL"
```

Each run needs `session/trace.jsonl` or its gzip equivalent, with recorded
compiler inputs. The optional probes vary wool stock (`stock`), remove
obsidian gains (`no_gain`), add a bow and arrows (`armed`), or vary a
furnace inspection (`furnace`). Select frames containing those facts.
Supply responses in batch order as JSONL arrays of group, key, version,
elapsed seconds and response object. Without `--model`, the report requires
all responses to match the first model.
