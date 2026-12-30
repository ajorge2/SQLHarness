# Full JoinConf \(L,z\) GPU search

> Research note from November 2026, lightly trimmed. `experiments/` paths are local run folders that are not published here. The 500 questions are the October 2026 BIRD Mini-Dev release.

Date: 2026-11-12  
Status: completed  
Evaluation policy: in-sample hyperparameter optimization

## Question

For the proposed join-candidate workflow, which propagation depth \(L\) and exponent \(z\) make the known gold joins rank most highly among the possible field pairs?

The implementation follows the project definition:

\[
\operatorname{JoinConf}(f_i,f_j)=\operatorname{FieldConf}^{(L)}(f_i,f_j).
\]

## What ran

```mermaid
flowchart LR
    A[11,238 frozen Astra cell-similarity judgments] --> B[76 gold-containing table-pair tensors]
    C[344 questions with resolvable joins] --> D[504 weighted gold-join occurrences]
    B --> E[PyTorch recurrence on Tesla T4]
    D --> E
    E --> F[8 L values × coarse z grid]
    F --> G[6 local z-refinement rounds]
    G --> H[Rank gold field pairs]
    H --> I[Select by MRR, Hit@1, then margin]
```

The depth grid was:

\[
L\in\{2,4,8,16,32,64,128,256\}.
\]

Every depth started with the same coarse exponent grid:

\[
z\in\{1,1.5,2,3,4,6,8,12,16\}.
\]

The search then ran six midpoint-refinement rounds around the current winner for every \(L\). In total it evaluated 22 distinct \(z\) values across all eight depths.

The ranking objective was lexicographic:

1. mean reciprocal rank (MRR);
2. Hit@1;
3. normalized margin between each gold join and its strongest rival.

The run used all 344 questions whose gold SQL could be resolved to field-to-field joins. Those questions contributed 504 weighted gold-join occurrences and 82 distinct gold field pairs across 76 table pairs.

## Result

The winning configuration was:

\[
\boxed{L=2,\qquad z=1.484375}
\]

| Metric | Winner |
|---|---:|
| Mean reciprocal rank | 0.831952 |
| Hit@1 | 71.43% |
| Hit@3 | 94.64% |
| Mean gold percentile | 98.79% |
| Mean normalized margin | 0.230067 |

Against the untuned \(L=2,z=1\) configuration:

| Metric | \(L=2,z=1\) | \(L=2,z=1.484375\) | Change |
|---|---:|---:|---:|
| MRR | 0.749710 | 0.831952 | +0.082242 |
| Hit@1 | 56.75% | 71.43% | +14.68 points |
| Hit@3 | 93.65% | 94.64% | +0.99 points |
| Mean gold percentile | 98.32% | 98.79% | +0.47 points |

## What increasing \(L\) showed

Increasing \(L\) did not improve the ranking. The best result for every tested depth from \(L=4\) through \(L=256\) was the same:

| Depths | Best observed \(z\) | MRR | Hit@1 | Hit@3 |
|---|---:|---:|---:|---:|
| \(L=2\) | 1.484375 | 0.831952 | 71.43% | 94.64% |
| \(L=4,8,16,32,64,128,256\) | approximately 1.46 | 0.827785 | 71.43% | 93.25% |

The identical results from \(L=4\) through \(L=256\) show that the recurrence has already reached a stable ranking by approximately the fourth propagation level. Very large \(L\) values therefore add compute without adding useful information for this formulation and dataset.

This is an important negative result: the impact comes from tuning the nonlinear exponent \(z\), not from repeatedly propagating confidence hundreds of times.

## Interpretation

The exponent controls how aggressively weak pieces of evidence are suppressed. At \(z=1\), weak similarities retain too much influence and only 56.75% of weighted gold joins rank first. Around \(z=1.48\), weak evidence is suppressed enough to raise Hit@1 to 71.43%. Past this narrow region, the rankings flatten or decline.

The best depth is only two iterations. That supports a simpler workflow:

1. calculate cell and field-name similarity once;
2. perform two alternating field/record confidence updates;
3. use \(\operatorname{FieldConf}^{(2)}\) as the proposed-join score;
4. expose the highest-scoring candidate joins to the SQL model first.

## Limits

This result does **not** yet prove an improvement in final SQL execution accuracy. It proves that the tuned JoinConf calculation ranks known join fields substantially better than the untuned equation on the same labeled examples.

Because all resolvable examples were used to choose \(L\) and \(z\), these are in-sample optimization numbers, not held-out generalization numbers. The next accuracy test must freeze \(L=2,z=1.484375\), inject the ranked candidate joins into the FK-blind SQL workflow, and compare execution accuracy against the existing FK-blind frontier-model baseline of 301/388 (77.58%).

## Reproducibility artifacts

- Search implementation: `scripts/search_join_confidence_hyperparameters_colab.py`
- Colab notebook: `notebooks/join-confidence-full-L-z-search.ipynb`
- Exact result JSON: `experiments/join-confidence-l2-z-batch-01/results/full-L-z-search.json`
- Frozen Astra scores: `experiments/join-confidence-l2-z-batch-01/astra-scores/scores.jsonl`
- Question-level gold joins: `experiments/join-confidence-l2-z-batch-01/prepared/all-question-gold-joins.json`
- Field-pair universe: `experiments/join-confidence-l2-z-batch-01/candidates/all-field-pair-scores.jsonl`

Result SHA-256:

```text
46bf8dbce17368f1caa4c8bcedafa6f098d14c346151fcd1ae2994059641235d
```
