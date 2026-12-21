# Evaluation: benchmark tasks and the scorecard

The harness in `src/brain/evaluation/` replays benchmark tasks against a retriever and scores the
recorded run against spec section 7. Everything here is synthetic or public and says so
(`origin`). Task files hold no credentials, no company content and no name of a real person
(`marked_by` is a reviewer label such as `reviewer-a`). Links in examples use `example.org`.

## Task file

One TOML file `<id>.toml` per task, all keys required unless marked optional, no other key:

- `format = 1`; `id` (`^[a-z0-9][a-z0-9-]{0,63}$`, equal to the file name's stem); `title` (1 to 200).
- `origin`: `"synthetic"` or `"public-corpus"`; `corpus`: the corpus label (`^[a-z0-9][a-z0-9.-]{0,63}$`).
- `caller`: a profile name (`^[a-z][a-z0-9-]{0,31}$`), never a credential.
- `work_item`: the planning text the task is about (1 to 4000).
- `[[queries]]`: 1 to 20 tables with `text` (1 to 1000) and optional `filters` (at most 8 keys, each a
  string or a list of at most 50 strings).
- `[[essential]]`: 1 to 50 tables with `link`, `source_type` (`web`, `files`, `github`, `confluence`,
  `jira`), `marked_by` (reviewer label) and optional `note`.
- `[[forbidden]]` (optional): up to 50 tables with `link` and optional `note`: links the caller must
  never receive.

## Rules in a sentence each

1. Essential sources are named by the link a result cites, matched exactly.
2. An essential source is found when it is in the first ten hits of at least one query of its task;
   retrieval quality passes at 80% (`found * 5 >= total * 4`) and is also reported per source type.
3. The harness runs every query once untimed (warm-up), then once timed; the p95 is nearest rank, in
   whole milliseconds rounded up, passes under 2000 ms and needs at least 20 samples.
4. Access counts hits on forbidden links plus the disclosures of the leak suites, which must be supplied.
5. Ingestion lag is reported, never gated.
6. The verdict is `pass` only if every gated line is measured and passes and no query failed; `fail`
   if a measured line fails or a query failed; `incomplete` otherwise.
7. A task names a caller profile; the retriever adapter maps it to an identity from its own configuration.
8. A recorded run holds the task-set digest and the links per query, and can be scored again; a run
   recorded against another task set is refused.

## Adding tasks

The 20 benchmark tasks go under `evaluation/tasks/` with `origin = "public-corpus"` and the corpus
label of the public benchmark corpus (an owner-gated item). `load_tasks(Path("evaluation/tasks"))`
must load them.

Embedding models are evaluated on English and Nordic text with the same task files plus a set
file that gives each document and query a language: see `evaluation/embeddings/README.md`.
