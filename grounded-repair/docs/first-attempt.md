# JoinConf versus frontier-only SQL generation

> Research note from November 2026, lightly trimmed. `experiments/` paths are local run folders that are not published here. The 500 questions are the October 2026 BIRD Mini-Dev release.

Date: 2026-11-12

## Result

The current JoinConf-guided workflow does not improve aggregate BIRD Mini-Dev execution accuracy.

| Evaluation | Frontier only | JoinConf guided | Net change |
|---|---:|---:|---:|
| FK-blind join subset | 301/388 (77.58%) | 293/388 (75.52%) | -8 answers (-2.06 pp) |
| Full normal-schema set | 391/500 (78.20%) | 389/500 (77.80%) | -2 answers (-0.40 pp) |

These are official execution-accuracy results: the predicted SQL and gold SQL were executed against the relevant SQLite database, and their result sets were compared.

## What changed

The corrected JoinConf arm regenerated SQL without seeing the frontier baseline SQL. The baseline-selected tables were used internally to select relevant JoinConf candidate groups, but the model received the question, schema, evidence, and ranked candidate joins and generated a new answer.

| Evaluation | SQL changed | Baseline error fixed | Correct baseline broken |
|---|---:|---:|---:|
| FK-blind join subset | 282/388 | 14 | 22 |
| Full normal-schema set | 304/500 | 12 | 14 |

This establishes two things simultaneously:

1. JoinConf has enough influence to change SQL and recover some frontier-model failures.
2. The current workflow applies that influence too broadly: regressions outnumber recoveries.

## Results by database

JoinConf performed better on three databases in the FK-blind evaluation:

| Database | Frontier only | JoinConf guided | Change |
|---|---:|---:|---:|
| `toxicology` | 20/29 | 22/29 | +2 |
| `card_games` | 32/36 | 33/36 | +1 |
| `debit_card_specializing` | 8/10 | 9/10 | +1 |

It performed better on four databases in the normal-schema evaluation:

| Database | Frontier only | JoinConf guided | Change |
|---|---:|---:|---:|
| `toxicology` | 23/32 | 26/32 | +3 |
| `european_football_2` | 27/31 | 29/31 | +2 |
| `thrombosis_prediction` | 70/86 | 72/86 | +2 |
| `card_games` | 59/69 | 60/69 | +1 |

`toxicology` and `card_games` improved in both conditions, making them the clearest evidence that JoinConf may be capturing a database-specific join signal rather than producing only random variation. This remains a hypothesis until the gain cases are inspected and reproduced on held-out questions.

## FK-blind gain and loss cases

JoinConf corrected question IDs:

`59, 112, 154, 213, 234, 235, 292, 371, 417, 458, 478, 480, 483, 494`

JoinConf regressed question IDs:

`1, 9, 21, 26, 35, 37, 40, 47, 77, 130, 146, 173, 206, 208, 236, 256, 324, 345, 396, 398, 482, 489`

## Normal-schema gain and loss cases

JoinConf corrected question IDs:

`112, 129, 173, 177, 213, 371, 417, 458, 467, 476, 480, 483`

JoinConf regressed question IDs:

`9, 26, 37, 47, 130, 231, 234, 235, 239, 336, 339, 346, 378, 396`

## Important diagnostic history

An earlier integration produced exactly the same accuracy as the frontier baseline because its prompt showed the original SQL and instructed the model to preserve it unless there was concrete proof of an error. All outputs were unchanged. That run was accurate but did not test the JoinConf hypothesis. The results above come from the corrected guided-regeneration workflow and therefore supersede that integration as the meaningful comparison.

## Interpretation

The evidence does not support claiming that this version of SQLHarness is more accurate than the frontier model alone. It does support a narrower and actionable claim: the join-ranking signal can rescue a nontrivial set of frontier-model failures, but the system still lacks a reliable policy for deciding when to intervene.

The next experiment is a selective intervention gate. It should use only information available before evaluation, such as the top JoinConf score, its margin over the next candidate, agreement with declared foreign keys, and agreement with the model's independently proposed join, to decide whether to expose or enforce candidate joins. The gate must be selected on an exposed question-level subset and measured on separate held-out questions. It must not use gold execution outcomes at inference time.

## Reproducibility anchors

- JoinConf depth: `L = 2`
- JoinConf exponent: `z = 1.484375`
- Generator: `gpt-6-astra`, medium reasoning
- Official evaluator commit: `1c49a375e76c471e218564da3f4617513d33e371`
- FK-blind database contents were unchanged; only declared foreign keys were removed.
- Generation completed with zero failed model calls in both corrected arms.

Local result files:

- `experiments/frontier-baseline/results/evaluation-summary.json`
- `experiments/join-confidence-guided-fkblind-l2-z1.484375/results/evaluation-summary.json`
- `experiments/frontier-baseline-full500-nonblind/results/evaluation-summary.json`
- `experiments/join-confidence-guided-full500-nonblind-l2-z1.484375/results/evaluation-summary.json`
