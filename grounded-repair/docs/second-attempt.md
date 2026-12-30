# Full 500-question generalized grounded repair

> Research note from November 2026, lightly trimmed. `experiments/` paths are local run folders that are not published here. The 500 questions are the October 2026 BIRD Mini-Dev release.

Date: 2026-11-12


## Headline result

Applying the generalized repair workflow uniformly to all 500 BIRD Mini-Dev questions increased official execution accuracy from **391/500 (78.20%)** to **414/500 (82.80%)**.

| Workflow | Correct | Accuracy | Change |
|---|---:|---:|---:|
| Frontier only | 391/500 | 78.20% | n/a |
| General grounded repair | **414/500** | **82.80%** | **+23, +4.60 pp** |

One of the 23 official points came from an unchanged, slow query that timed out after 60.1 seconds in the baseline evaluation but completed in 56.3 seconds in the repair evaluation. The reproducible answer-changing effect is therefore:

- **22 frontier errors corrected**
- **0 correct frontier answers broken**
- **+4.40 percentage points from changed SQL**

## Selectivity

The workflow reviewed the frontier SQL rather than regenerating every answer from scratch.

| Outcome | Count |
|---|---:|
| Frontier SQL preserved exactly | 471/500 |
| SQL changed | 29/500 |
| Wrong → correct | **22** |
| Correct → wrong | **0** |
| Correct → correct | 2 |
| Wrong → wrong | 5 |

Among the 29 interventions, correctness increased from 2/29 to 24/29. The workflow left all 471 other SQL strings untouched.

The earlier JoinConf regeneration changed 304/500 answers and scored 389/500. The grounded repair is both more accurate and substantially more selective.

## General workflow

The same rules were applied to every database. There was no hard-coded California/Toxicology router in this run.

For each frontier query, the workflow:

1. Parses the physical tables selected by the frontier model.
2. Ranks JoinConf relationships for those table pairs.
3. Retains a candidate when at least one field is fully unique among its non-null cells, or when two repeated fields both map completely into the same unique, same-named entity anchor.
4. Profiles the actual database values:
   - exact distinct values for low-cardinality columns;
   - non-null and distinct counts for larger text columns;
   - text-length ranges and representative examples.
5. Shows the original frontier SQL to the repair model.
6. Permits a change only when the join evidence or stored-value profile proves a join, join type, field, or literal inconsistent with the database.
7. Instructs the model to preserve every other projection, predicate, aggregation, ordering, limit, and table choice.

The full run used `gpt-6-astra` with medium reasoning, `L = 2`, and `z = 1.484375`.

## Database results

| Database | Frontier | Repaired | Net |
|---|---:|---:|---:|
| `california_schools` | 31/49 | **35/49** | **+4** |
| `card_games` | 59/69 | 59/69 | 0 |
| `codebase_community` | 27/31 | 28/31 | +1 timeout fluctuation |
| `debit_card_specializing` | 12/14 | 12/14 | 0 |
| `european_football_2` | 27/31 | 27/31 | 0 |
| `financial` | 37/46 | 37/46 | 0 |
| `formula_1` | 49/55 | 49/55 | 0 |
| `student_club` | 24/37 | **27/37** | **+3** |
| `superhero` | 32/50 | **35/50** | **+3** |
| `thrombosis_prediction` | 70/86 | **73/86** | **+3** |
| `toxicology` | 23/32 | **32/32** | **+9** |

No database lost net accuracy. The only non-causal database change was `codebase_community` question 132, whose unchanged SQL crossed the 60-second timeout boundary.

## The 22 verified corrections

Corrected question IDs:

`16, 32, 35, 44, 305, 309, 331, 347, 358, 375, 421, 431, 460, 468, 471, 472, 474, 476, 480, 483, 492, 494`

### California Schools: 4

Questions `16`, `32`, `35`, and `44` supplied 13-digit CDS codes while the database stored 14-character codes with a leading zero. The profile proved the identifier format, and the repair added the missing zero without changing the joins or remaining query logic.

### Student Club: 3

- Question `305`: `Electrical and Computer Engineering` → stored value `Electrical and Computer Engineering Department`.
- Question `309`: `advertising` → stored category `Advertisement`.
- Question `331`: `Political Science` → stored value `Political Science Department`.

### Superhero: 3

- Questions `347` and `375`: the database uses `-`, not an empty string, for an unknown full name.
- Question `358`: the database uses an empty publisher name rather than `NULL` for the non-real publisher row that must be excluded.

### Thrombosis Prediction: 3

- Question `421`: selected the stored Rheumatoid Arthritis/Factor field represented by `RA` rather than `RF`.
- Question `431`: unrecorded sex is stored as an empty string rather than `NULL`.
- Question `460`: expanded an exact `SjS` equality to the set of stored compound diagnosis values containing an actual Sjögren's diagnosis.

### Toxicology: 9

Questions `468`, `471`, `472`, `474`, `476`, `480`, `483`, `492`, and `494` used uppercase chemical symbols. The database stores lowercase symbols. The repair corrected only those literals.

## What caused the gain

None of the 22 verified fixes changed a join predicate. The direct measured improvement came from:

- identifier normalization;
- exact categorical-value grounding;
- missing-value representation;
- selecting the field that actually stores a requested concept;
- expanding a semantic category to the matching stored values.

The join evidence remained useful as a constraint: it let the repair model preserve the established relationship structure while changing only proven field/value mismatches. However, this experiment does **not** demonstrate an accuracy gain caused directly by JoinConf.

## Why this matters

The frontier model usually produced structurally plausible SQL. Its errors often came from assuming how the database represented a concept rather than checking the actual storage format. The repair layer converts those guesses into verified choices while avoiding broad regeneration.

The concrete architecture is therefore:

```text
plain-language question
        ↓
frontier SQL proposal
        ↓
relationship evidence + real value profile
        ↓
conservative evidence-bounded repair
        ↓
SQL execution
```

## Limitations

- This workflow was developed after inspecting failures in California Schools and Toxicology, then evaluated on the same 500-question benchmark. It is not a frozen held-out result.
- Nine verified gains occurred in three databases outside that targeted design scope, which suggests transfer but does not replace a held-out evaluation.
- Exact value profiling assumes the system is authorized to inspect the target database before generating SQL.
- High-cardinality value profiling currently supplies shapes and examples rather than a targeted retrieval index.
- The repair model still changed five wrong answers without fixing them. Those cases should be used for the next diagnostic, not silently counted as success.

## Reproducibility

- Experiment: `experiments/grounded-join-repair-full500-entity-anchor-l2-z1.484375`
- Official summary: `experiments/grounded-join-repair-full500-entity-anchor-l2-z1.484375/results/evaluation-summary.json`
- Baseline: `experiments/frontier-baseline-full500-nonblind`
- Preparation code: `scripts/prepare_join_confidence_repair.py`
- Official evaluator commit: `1c49a375e76c471e218564da3f4617513d33e371`

