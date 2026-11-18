# SQLHarness: technical brief

GPT-6 Astra writes a first SQL query from a plain-English question and the database schema. SQLHarness finds plausible connections to other tables and surfaces stored values a repair model can use to catch queries that run successfully but return the wrong answer.

The evaluation uses [BIRD Mini-Dev](https://bird-bench.github.io/), a research benchmark that runs SQL generated from plain-English questions against databases and compares the returned rows with reference answers. Across 500 questions and 11 SQLite databases, Astra alone answered 391 correctly. With SQLHarness reviewing its first attempt, 424 queries returned the expected results.

## Results

| Workflow | Correct queries | Execution accuracy | Mean model-call time |
| --- | ---: | ---: | ---: |
| GPT-6 Astra direct | 391 / 500 | 78.2% | 8.38 s |
| Earlier grounded repair | 414 / 500 | 82.8% | — |
| SQLHarness with candidate expansion | 424 / 500 | 84.8% | 27.50 s |

SQLHarness corrected 37 direct-model misses and regressed on four answers that were already correct, for a net gain of 33 or 6.6 percentage points. The mean times sum the recorded model calls per question, including table-relevance and repair calls when used. Offline database preparation, retrieval, and SQL execution are excluded. The relevance call ran on 467 questions and averaged 10.72 seconds when invoked. Repair ran on 498 and averaged 9.15 seconds when invoked.

The official BIRD evaluator compared the sets of rows returned by each candidate and reference query. Prompts in this 500-question development run included the supplied schema with its declared foreign keys. JoinConf’s settings were tuned using known joins from Mini-Dev, so the result describes this development set. The measured gain applies to the complete repair workflow.

| Database | Questions | Direct model | SQLHarness |
| --- | ---: | ---: | ---: |
| California schools | 49 | 31 | 37 |
| Card games | 69 | 59 | 62 |
| Codebase community | 31 | 27 | 27 |
| Debit card | 14 | 12 | 13 |
| European football | 31 | 27 | 28 |
| Financial | 46 | 37 | 37 |
| Formula 1 | 55 | 49 | 49 |
| Student club | 37 | 24 | 29 |
| Superhero | 50 | 32 | 38 |
| Thrombosis | 86 | 70 | 73 |
| Toxicology | 32 | 23 | 31 |

## How the repair workflow works

1. **Prepare reusable join evidence.** JoinConf scores cross-table column pairs using column names and a seeded sample of up to 16 rows per table. Column similarities weight record comparisons, and the resulting record scores weight the next column comparison. The selected settings use two rounds of updates and an exponent of 1.484375 to reduce the influence of weak similarities. Scores are computed from database copies with the foreign-key declarations removed.
2. **Start from the first attempt.** GPT-6 Astra generates SQL. SQLHarness parses the draft and uses referenced columns to search for candidate connections, including connections to tables absent from the draft.
3. **Rank candidates for the question.** A structurally plausible candidate has a unique side or a shared unique column that identifies the same entity. A relevance pass considers whether the candidate table supplies data the question asks for. The repair prompt pairs these hints with profiles of actual stored values.
4. **Review and execute.** A model keeps or revises the draft using the supplied evidence. The evaluator compares the revised query’s output against the reference result on the same database.

An earlier test that supplied join hints during regeneration scored 389/500 with the original schema and 293/388 with foreign keys hidden. The matching direct-model baselines were 391/500 and 301/388. Those runs motivated using the hints alongside table relevance and stored values in a targeted review.

## Query trace for a missed table

BIRD Mini-Dev question 162 asks for the number of small and medium-sized business customers who bought gasoline in February 2013. The accompanying evidence specifies gasoline (motor fuel).

**Direct GPT-6 Astra returned 0.**

```sql
SELECT COUNT(DISTINCT c.CustomerID)
FROM customers AS c
JOIN transactions_1k AS t ON t.CustomerID = c.CustomerID
JOIN products AS p ON p.ProductID = t.ProductID
WHERE c.Segment = 'SME'
  AND t.Date >= '2013-02-01'
  AND t.Date < '2013-03-01'
  AND t.Amount > 0
  AND (LOWER(p.Description) LIKE '%gasoline%' OR LOWER(p.Description) LIKE '%petrol%');
```

The transaction sample covers August 23–26, 2012. The query’s February 2013 filter could therefore match no rows.

**SQLHarness returned 1,518.**

```sql
SELECT COUNT(DISTINCT c.CustomerID)
FROM customers AS c
JOIN yearmonth AS ym ON ym.CustomerID = c.CustomerID
WHERE c.Segment = 'SME'
  AND ym.Date = '201302'
  AND ym.Consumption > 0;
```

The repair used `yearmonth`, which stores monthly consumption and contains `201302`. The result matches the BIRD reference query, which uses positive monthly consumption as its proxy for gasoline purchases. The `yearmonth` table has no product column. The schema supplied to both workflows already declared the customer relationship, so the repair recovered a join the first query overlooked.

## Archive of the original intent-graph and MCP study

The original prototype evaluated intent graphs and reusable SQL fragments and exposed a separate read-only execution boundary over MCP. On its five-query comparison, direct generation scored 4/5 and both structured variants scored 3/5.

<details>
<summary>Read the original technical brief</summary>

SQLHarness is an applied AI engineering and natural language processing research project investigating whether explicit semantic structure can improve natural-language-to-SQL systems over a direct call to a frontier large language model.

## Research question

Can a system externalize the model's interpretation of a business request into a task-oriented intent graph, connect pieces of that graph to reusable SQL primitives, and use a lightweight model to assemble the final query—while preserving or improving execution accuracy and reducing cost and latency?

The project is not premised on the structured system automatically winning. Its purpose is to measure where explicit structure helps, where direct generation remains better, and which component causes each failure.

## Intended architecture

1. **Input:** a natural-language business question, database schema, and optional task evidence.

2. **Model A — intent parser:** converts the request into a task-specific semantic graph containing entities, operations, filters, comparisons, aggregation, ordering, and relationships. The graph is inspired by Abstract Meaning Representation (AMR), but focuses on SQL-relevant intent rather than general linguistic coverage.

3. **Model B — fragment retriever:** represents contextual pieces of the intent graph as numerical vectors (embeddings) and retrieves parameterized SQL primitives. It maps local semantic meaning to possible SQL realizations rather than translating the entire graph at once.

4. **Lightweight assembler:** combines the graph, retrieved fragments, and schema into one executable SQL proposal.

5. **Governed execution boundary:** parses the SQL abstract syntax tree (AST), checks schema references and read-only policy, applies time and row limits, and executes only allowed queries. The implemented Model Context Protocol (MCP) server controls this execution authority rather than merely wrapping an unrestricted database client.

6. **Evaluation:** compares executed results with reference (gold) answers and records accuracy, validation decisions, failure stage, latency, token usage, and cost.

## Proposed training approach

The proposed first learning phase would repeatedly sample a capable teacher model on unlabeled training inputs. The goal is to observe the teacher's current solution space: the alternative semantic decompositions and SQL patterns it associates with similar requests.

Those samples bootstrap two learnable relationships:

- natural language plus schema → task-oriented intent graph;

- contextual intent fragment → distribution over SQL fragments.

Reference question–SQL training pairs would then correct behavior inherited from the teacher model. The current working plan is to use gold data first to improve fragment selection, then obtain SQL-consistent graph targets for the gold pairs, and finally use those targets to improve the intent parser. How to derive and supervise these graph targets remains a research decision to validate, not a completed result.

Free-form chain-of-thought is not treated as ground truth. Any teacher-generated semantic representation must follow a constrained schema and be checked against the generated SQL and database schema.

## Evaluation design

The principal benchmark is BIRD-SQL. Every system arm receives the same frozen question, evidence, database schema, execution limits, and evaluator.

- **Arm A:** direct generation with a fixed frontier-model version.

- **Arm B:** complete SQLHarness pipeline.

- **Ablations:** remove the intent graph, remove fragment retrieval, and vary the final assembler so the contribution of each component can be isolated.

Primary outcome: official BIRD execution accuracy.

Secondary outcomes: cost per correct query, total model tokens, end-to-end and per-stage latency, validation rejection rate, execution failure rate, abstention rate, and an error taxonomy covering intent parsing, schema linking, retrieval, assembly, and execution.

A separate untouched test set is intended for a future benchmark-scale comparison. Development uses training data and a separate validation split. Published BIRD results will use the official evaluator rather than only the project's local comparator.

## Research iterations and resulting decisions

The implementation developed through separate checks of the representation, retrieval, execution boundary, and end-to-end result. Each step narrowed a different uncertainty; a working harness was not counted as evidence that the structured approach outperformed direct generation.

1. **Define the representation:** Audit 25 diverse BIRD questions across 11 databases and 27 SQL demands, then revise the intent graph to version 0.2. Directed roles, schema grounding, and bounded generation made graph errors inspectable before retrieval.

2. **Check the experiment machinery:** Freeze a 500-example reference-query preflight and run small direct-generation and intent-graph pilots. Reference-query executability and graph validity test infrastructure and representation, not end-to-end model quality.

3. **Run the first structured slice:** Extract 48 fragments from seven examples and compare on three excluded examples. Both arms answered two correctly; parser timeout and higher structured usage argued against assuming the decomposition was already efficient.

4. **Isolate retrieval, then compare the expanded system:** On the 20-train/five-held-out split, inspect catalog coverage and lexical, dense, and learned ranking separately. Direct generation scored 4/5 while both structured variants scored 3/5; ranking changes did not improve final correctness.

5. **Choose the next work from the failure evidence:** Expand structural catalog coverage and distill the parser before more ranker optimization. These remain proposals; the completed study does not demonstrate an accuracy, latency, or token advantage over direct generation.

## Implementation and diagnostic findings

- BIRD-format JSON and JSONL loading.

- SQLite schema introspection.

- A provider-neutral SQL generation interface.

- A structured OpenAI Responses API baseline adapter.

- A separate temporary, read-only Codex CLI (command-line interface) adapter for development runs without an API key.

- SQLGlot AST parsing, read-only enforcement, and schema checks.

- Read-only SQLite execution with time and row limits.

- Candidate-versus-gold execution-result comparison.

- Per-example JSONL traces and aggregate run summaries.

- Offline automated tests and deterministic, no-key fixtures.

- A browser trace inspector showing both an accepted read and a rejected destructive proposal.

- A v0.2 phrase- and evidence-grounded intent-graph contract, revised against 25 diverse BIRD questions spanning all 11 databases and 27 SQL demands.

- Validation of graph-edge direction and roles, exact schema-candidate checks, unambiguous text-span offset repair with raw-versus-repaired reporting, and bounded graph-generation timeouts.

- A five-example live intent-generation pilot that exposed inconsistent graph-edge direction and longer generation times on complex requests.

- A separate five-dimension human rubric for request coverage, operator correctness, scope attachment, output fidelity, and schema grounding; the first diagnostic review produced three strict passes and flagged one possible BIRD annotation issue.

- A frozen Arm A preflight that fingerprints the 500-example dataset, 11 databases, prompt, source tree, environment, model settings, pricing snapshot, and official evaluator revision before inference.

- A five-query Codex CLI smoke test: 4/5 locally correct, 5/5 valid and executable, 6.34-second mean model latency, and 75,206 CLI-reported tokens. This is explicitly labeled as diagnostic evidence rather than a benchmark result.

- A first held-out end-to-end slice: seven development examples yielded 48 parameterized fragments, and three held-out examples compared direct generation with the intent-graph/retrieval/assembly path. Both scored 2/3. SQLHarness answered two correctly and abstained on one parser timeout, but was materially slower and used more reported inference tokens. The result is preserved as a diagnostic, not framed as a win.

- A concrete benchmark-quality finding from that slice: one direct error followed BIRD's supplied `COUNT > 2` evidence, while the question and gold SQL specify “two or more” / `COUNT >= 2`. The project records that case as conflicting supervision rather than silently calling it a clean model failure.

- An assembler-independent retrieval evaluator that extracts parameterized relevance targets from held-out gold SQL and reports catalog coverage, strict Recall@k (required structures found among the top k results), catalog-conditional Recall@k (limited to structures present in the catalog), and graph availability separately. The first three-example diagnostic finds 100% broad operation-kind coverage, 43.75% exact structural catalog coverage, and 12.5% strict micro Recall@12 on the two usable graphs (33.33% conditioned on the exact structure existing in the corpus).

- A frozen retrieval comparison with 20 training and five held-out examples compares word matching (lexical), embeddings (dense), and a learned reranker. BGE-small reaches 23.08% strict micro Recall@3 versus 15.38% for lexical and learned retrieval. The learned reranker raises Recall@1 to 15.38% but loses a relevant structure by rank 12, making the small-data failure visible rather than selecting it away.

- Repeated-teacher analysis: among two examples with multiple valid graphs, mean Jaccard overlap is 0.472 for node signatures and only 0.102 for edge signatures. Teacher graphs are therefore treated as a variable distribution rather than unquestioned labels.

- A real MCP v2 server with five typed tools backed by the same `DatabaseAuthority` used in evaluation. An in-memory client test proves that mutation is blocked before contact while an allowed read succeeds.

- A bounded one-retry correction path driven only by validator or database errors, plus explicit abstention.

- A final frozen five-example comparison reproduced by the pinned BIRD per-query executor: direct GPT-6 Astra scores 4/5, while SQLHarness with either dense or learned retrieval scores 3/5. The result rejects the performance hypothesis at this scale.

The offline fixtures prove that the evaluation and policy paths execute. They are not presented as evidence of model quality.

## Study conclusion

The development study and governed execution system are complete. The direct call wins this slice. Explicit structure currently contributes inspectability, failure localization, and governed execution, but does not improve the trade-off among accuracy, latency, and token use.

Future research is deliberately narrower: distill Model A into a smaller model so graph construction no longer requires a frontier-model call, expand exact SQL-fragment catalog coverage beyond 58.82%, and train fragment alignment on substantially more than 16 usable graphs. A full production-API BIRD run remains a separate benchmark-scale follow-on and is not yet established evidence.

## Research and engineering scope

The research question is whether explicit semantic representations improve compositional language understanding. The engineering system provides reproducible evaluation, model routing, structured intermediate state, safety policy, bounded execution, tracing, and calibrated measurement.

The five-example slice does not establish benchmark-scale accuracy, cost reduction, or latency improvement. Its measured loss is reported precisely because the current structured pipeline has not earned its additional inference cost.

</details>
