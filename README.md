# SQLHarness

SQLHarness helps an AI model turn plain-English questions into correct database queries.

A wrong query often still runs and returns a believable number, so nothing tells you the answer is wrong. SQLHarness lets the model write its query first, then has it review that query against evidence from the database itself.

## Results

500 questions across 11 SQLite databases, from the October 2026 release of [BIRD Mini-Dev](https://huggingface.co/datasets/birdsql/bird_mini_dev), scored with BIRD's official execution-accuracy evaluator:

| Workflow | Correct | Accuracy |
|---|---:|---:|
| GPT-6 Astra on its own | 391/500 | 78.2% |
| First attempt: join scores given before writing the query | 389/500 | 77.8% |
| **SQLHarness: review after writing the query** | **424/500** | **84.8%** |

The final version corrected 37 answers and made 4 correct ones incorrect.

Every query it wrote is in [`predictions.jsonl`](grounded-repair/results/predictions.jsonl), and you can [recheck the score](#recheck-the-score) without any AI calls.

## How it works

```mermaid
flowchart LR
    Q[Question] --> A[Model writes<br/>a first query]
    A --> B[Score which columns<br/>could link the tables]
    B --> C[Look up the values<br/>stored in those columns]
    C --> D[Model reviews its query<br/>against the evidence]
    D --> E[Run the query]
```

1. **First query.** The model writes SQL from the question and the schema, as normal.
2. **Join scores.** Every pair of columns across two tables gets a score for how likely it is to link them, based on their names and sampled values. This runs once per database.
3. **Relevant tables.** Starting from the columns the first query used, the harness finds tables the model may have missed. A second model call rates how relevant each one is to the question.
4. **Stored values.** It reads how values are actually stored in the relevant columns. This catches mistakes like filtering for `'advertising'` when the database says `'Advertisement'`.
5. **Review.** The model sees its first query next to this evidence, and is told to keep the query unless the evidence supports a change. It changed 52 of the 500.

The order matters. My first attempt gave the model the join scores before it wrote anything. It rewrote 304 queries, correcting 12 answers but making 14 correct ones incorrect.

### Scoring the joins

Two columns probably link two tables if their values match in rows about the same thing. But to know which rows are about the same thing, you need to know which columns match.

SQLHarness starts with a rough score for every column pair, uses those to score how well the rows match, then uses the row scores to rescore the columns. Two rounds worked best, and up to 256 didn't help. Tuning how much weak matches count put the right pair first 71% of the time, up from 57%.

The math is in [`join_confidence.py`](grounded-repair/src/sqlharness_v2/join_confidence.py), and the tuning is written up [here](grounded-repair/docs/tuning-the-join-score.md).

## Limits

- **It isn't a held-out result.** I developed the workflow and tuned the join scores on the same 500 questions, so this doesn't show how well it works on new databases.
- **It's slower.** A question takes 27.5 seconds of model time on average, up from 8.4.
- **It reads the data.** Stored values go into the model's prompt, so it needs permission to see them.
- **Declared links were visible.** The model saw the foreign keys these databases declare, in both the baseline and the final run. The join scores were computed without them.
- **Scores aren't comparable across releases.** The October 2026 questions are mostly new, and 460 of the 500 are rated challenging.

## Recheck the score

Download the October 2026 questions (`data/mini_dev_sqlite.jsonl`) and the databases from [BIRD](https://github.com/bird-bench/mini_dev), then run:

```bash
cd grounded-repair
uv run python scripts/rescore_predictions.py \
  --dataset /path/to/mini_dev_sqlite.jsonl \
  --database-root /path/to/dev_databases
```

It takes a minute or two and makes no AI calls. My own recheck gave 391 and 427. The three extra are queries that hit the official run's 60-second limit and finished in time on the recheck. I report the official 424.

## What's in this repo

- [`grounded-repair/`](grounded-repair/README.md): the version described above, with its code, tests, results and research notes.
- [`src/sqlharness/`](docs/intent-graph-version.md): the first version, which turned questions into intent graphs. It scored lower than the model alone on a five-question test, so I moved on from it.
- [`docs/mcp.md`](docs/mcp.md): an MCP server with read-only, limited database access. It runs the first version, not grounded repair.

Project page: https://andrewjorge.com/SQLHarness/

## License

My code is MIT licensed. BIRD's questions and databases keep their own license (CC BY-SA 4.0) and aren't included here. See [third-party notices](THIRD_PARTY_NOTICES.md).
