# SQLHarness anchor-expansion: full 500-question result

> Research note from November 2026, lightly trimmed. `experiments/` paths are local run folders that are not published here. The 500 questions are the October 2026 BIRD Mini-Dev release.

## Result

- Dataset: BIRD Mini-Dev, 500 questions across 11 databases
- Frontier baseline: 391/500 correct (78.2% execution accuracy)
- SQLHarness: 424/500 correct (84.8% execution accuracy)
- Absolute improvement: +6.6 percentage points
- Additional correct answers: +33 net
- Gross changes: 37 frontier misses repaired; 4 frontier successes regressed
- Preserved frontier successes: 387/391

## Accuracy by database

| Database | Questions | Frontier correct | SQLHarness correct | Net change |
|---|---:|---:|---:|---:|
| california_schools | 49 | 31 | 37 | +6 |
| card_games | 69 | 59 | 62 | +3 |
| codebase_community | 31 | 27 | 27 | 0 |
| debit_card_specializing | 14 | 12 | 13 | +1 |
| european_football_2 | 31 | 27 | 28 | +1 |
| financial | 46 | 37 | 37 | 0 |
| formula_1 | 55 | 49 | 49 | 0 |
| student_club | 37 | 24 | 29 | +5 |
| superhero | 50 | 32 | 38 | +6 |
| thrombosis_prediction | 86 | 70 | 73 | +3 |
| toxicology | 32 | 23 | 31 | +8 |

## Timing

### One-time database warm-up

- Observed research-run span: 1 hour 51 minutes 21 seconds
- Workload: 1,162,878 sampled cell comparisons
- Size-normalized presentation metric: roughly 10 minutes per 100,000 sampled cell comparisons
- Equivalent rate: roughly 6 seconds per 1,000 sampled cell comparisons

The historical warm-up span was reconstructed from artifact timestamps. It includes batching, retries, and experimental hyperparameter work, so it is an observed rough metric rather than a clean production benchmark.

### Per-question latency after warm-up

| Stage | Invocations | Mean | Median | Maximum |
|---|---:|---:|---:|---:|
| Frontier SQL attempt | 500 | 8.38s | 7.11s | 58.58s |
| Candidate-table relevance | 467 | 10.72s | 8.88s | 23.78s |
| Repair review | 498 | 9.15s | 7.35s | 25.92s |
| Complete SQLHarness path | 500 | 27.50s | 26.48s | 74.06s |

The complete path includes the frontier attempt, the relevance call when candidate tables exist, and the repair review. Questions without a candidate-table relevance call contribute zero seconds for that stage.

## Evaluation controls

- Official BIRD execution-accuracy evaluator
- Evaluator commit: `1c49a375e76c471e218564da3f4617513d33e371`
- Comparison rule: `set(predicted_rows) == set(gold_rows)`
- Database variant: non-blind, with the supplied schema context
- Generation: GPT-6 Astra, medium reasoning
- Parallelism: 12 workers for relevance and repair generation
- Completed generations: 500/500
- Failed generations: 0

## Reproducible artifacts

- Frontier baseline: `experiments/frontier-baseline-full500-nonblind`
- Candidate inventory: `experiments/anchor-expansion-inventory-full500-v6`
- Table relevance: `experiments/anchor-expansion-table-relevance-full500-v6`
- Final repair and evaluation: `experiments/anchor-expansion-repair-full500-v6`

