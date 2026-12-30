# Grounded repair

The version of SQLHarness that scored 424/500. The [main README](../README.md) explains how it works and its limits. This page is for running it.

## Where things are

| Path | What it does |
|---|---|
| `src/sqlharness_v2/join_confidence.py` | The join score, written out directly |
| `src/sqlharness_v2/join_candidates.py` | Cheap signals that narrow down column pairs |
| `src/sqlharness_v2/cell_similarity.py` | How alike two values are |
| `scripts/prepare_join_confidence_repair.py` | Finds the evidence and builds each review prompt |
| `scripts/prepare_table_relevance.py` | Builds the table relevance prompts |
| `scripts/run_frontier_baseline.py` | Runs the model calls, each in its own clean session |
| `scripts/rescore_predictions.py` | Rechecks the published score with no model calls |
| `results/predictions.jsonl` | Both queries and both scores for all 500 questions |
| `docs/` | Notes on the [tuning](docs/tuning-the-join-score.md), [first attempt](docs/first-attempt.md), [second attempt](docs/second-attempt.md) and [final results](docs/final-results.md) |

## Tests

```bash
uv run --extra dev pytest
```

## Run the full workflow

This makes roughly 1,600 model calls through a signed-in [Codex CLI](https://github.com/openai/codex). These are the research scripts I used, not a packaged tool, so they run one stage at a time from this folder.

Put BIRD's databases in `data/join-confidence/dev_databases_with_foreign_keys` and its questions in `data/join-confidence/mini_dev_full_500.jsonl`.

**1. Score the joins, once per database**

```bash
uv run python scripts/create_fk_stripped_databases.py \
  --source-root data/join-confidence/dev_databases_with_foreign_keys \
  --destination-root data/join-confidence/dev_databases_no_foreign_keys
uv run python scripts/prepare_join_confidence_l2.py --dataset data/join-confidence/mini_dev_full_500.jsonl
uv run python scripts/find_plausible_join_candidates.py
uv run python scripts/prepare_astra_join_candidate_requests.py
uv run python scripts/score_astra_join_candidate_batches.py
uv run python scripts/run_join_confidence_l2_local.py --L 2 --z 1.484375
```

My original run prepared this step from the 388 questions whose correct query contains an explicit join. That only affects which questions are used to measure the scores, but the rerun won't be identical.

**2. Write the first queries**

```bash
uv run python scripts/prepare_frontier_baseline.py \
  --dataset data/join-confidence/mini_dev_full_500.jsonl \
  --database-root data/join-confidence/dev_databases_with_foreign_keys \
  --experiment-root experiments/baseline --allow-foreign-keys
uv run python scripts/run_frontier_baseline.py \
  --experiment-root experiments/baseline --output-schema schemas/sql-answer-v0.schema.json
```

**3. Find candidate tables and rate their relevance**

```bash
uv run python scripts/prepare_join_confidence_repair.py \
  --baseline experiments/baseline --output experiments/inventory \
  --workflow-mode grounded_anchor_expansion --L 2 --z 1.484375 \
  --require-unique-side --allow-shared-unique-anchor --include-value-profiles
uv run python scripts/prepare_table_relevance.py \
  --candidate-experiment experiments/inventory \
  --join-experiment experiments/join-confidence-l2-z-batch-01 \
  --output experiments/relevance
uv run python scripts/run_frontier_baseline.py \
  --experiment-root experiments/relevance \
  --output-schema schemas/table-relevance-v0.schema.json \
  --required-string-key analysis_summary
```

**4. Review the queries**

```bash
uv run python scripts/prepare_join_confidence_repair.py \
  --baseline experiments/baseline --output experiments/repair \
  --table-relevance-root experiments/relevance \
  --workflow-mode grounded_anchor_expansion --L 2 --z 1.484375 \
  --require-unique-side --allow-shared-unique-anchor --include-value-profiles
uv run python scripts/run_frontier_baseline.py \
  --experiment-root experiments/repair --output-schema schemas/sql-answer-v0.schema.json
```

**5. Score them**

`scripts/evaluate_frontier_baseline.py` uses BIRD's own evaluator. The published score used commit `1c49a375e76c471e218564da3f4617513d33e371`.
