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
- `[[essential]]`: 1 to 50 tables (none, and the key may be left out, only for a task that names a
  forbidden link: its right answer is nothing) with `link`, `source_type` (`web`, `files`, `github`, `confluence`,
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
label of the public benchmark corpus, `public-resolver`. `load_tasks(Path("evaluation/tasks"))`
must load them.

Embedding models are evaluated on English and Nordic text with the same task files plus a set
file that gives each document and query a language: see `evaluation/embeddings/README.md`.

## Running against a server

`python -m brain.evaluation TASKS CONFIG OUT_DIR` runs the task files of `TASKS` against a running
read API and writes `run.json` (the recorded run), `scorecard.json` and `scorecard.md` into
`OUT_DIR`. `run.json` lists under `unopened` the queries that the check of their hits turned down, so
scoring it again fails them too. It overwrites none. Every hit is opened through `read` with its citation; a hit that
does not open or does not hold the passage that search showed, an incomplete or failed answer is a
failed task. The hit is read at its revision and anchor, which has to work. The passage is looked
for there and, if it is not there (the lines of a Markdown or HTML item are its source, with the
markup), in the extracted text of the same revision at the same anchor (`form=extracted`). It is
looked for nowhere else, so it has to stand where it is cited, character for character (but for
blanks at its ends). Exit codes: 0 a scorecard was written, 1 a task could not be run, 2 usage or
configuration. A good or bad result changes no exit code.

`CONFIG` is TOML; paths are relative to its directory:

```toml
format = 1
address = "https://brain.example.org"
manifest = "manifest.toml"

[tokens]          # one file per caller profile of the tasks, holding that caller's bearer token
planner = "secrets/planner-token"
```

A token is read from its file only, and is never in an argument, the environment, output or an error.
The manifest names the corpus, its `origin` and every link a result of it may cite:
`format = 1`, `corpus`, `origin`, `links = [...]`. A run whose items do not all come from it is
refused.

## The synthetic corpus

`evaluation/synthetic/` holds an invented corpus of all five source types (`corpus.toml`), its
manifest and tasks for two callers, of whom one may not see everything. Three tasks have nothing as
their right answer. `tests/evaluation/test_synthetic_end_to_end.py` runs the whole way over it.

**What a synthetic run is worth.** It shows that the parts work together: five connectors,
extraction, index, search, read and the scorecard. It shows nothing about how good search is on real
text: the texts and tasks were written together, and the embedder is a stand-in. Its scorecard says
`not judged` instead of a verdict, and no gate of spec section 7 moves on it.

## The public corpus

`evaluation/public/` holds the public benchmark corpus `public-resolver` (M11-2): parts of two
Apache projects and articles of one EU regulation in five languages, recorded as files with their
sources and licences. Its `README.md` says whose the texts are, what was changed and what is made
up, the rights of its two callers among it. `tests/evaluation/test_public_corpus_end_to_end.py`
runs all of it through the five real connectors.

### The tasks over the public corpus

`evaluation/tasks/` holds 20 tasks (M11-3) with `corpus = "public-resolver"`: invented planning
requests, each with two or three queries and the sources a plan could not do without.
`tests/evaluation/test_public_tasks.py` checks their form; no service is needed.

**Who wrote and marked them: agents, no person.** One agent wrote the work items, callers, queries
and forbidden links. The essential sources were marked by agents in contexts of their own, which saw
only the ids, callers, work items and the files of `public/` (`marked_by = "agent-marker-a"`); their
lists are comments on issue #114 and were copied unchanged. Two tasks (`public-09`, `public-11`)
were replaced by `public-21` and `public-22` before the merge because the marks missed the required
spread over source types; a second marker context marked the two new ones.

**Running them over the public corpus locally** (with the `BRAIN_TEST_*` services of
`docs/developer-commands.md`): `SCORECARD_RUN_DIR=<empty directory> uv run pytest
tests/evaluation/test_public_scorecard.py` syncs the corpus, runs the command and then measures the
ingestion lag (`lag.json`). Green says that the run was made, nothing about its result. The result
is judged as the CI job `scorecard` judges it: `uv run python scripts/dev/scorecard_gate.py
<that directory> <directory of JUnit files> <output directory>`, which writes `scorecard.json` and
`scorecard.md` and exits 0 only on `pass`. The JUnit files are those of the two leak suites (`uv run
pytest tests/api/leak tests/mcp/leak --junitxml=<directory>/junit-leak.xml`); without a case of
every module of both, or with one skipped, the verdict is `incomplete`.

**What this is worth.** It is weaker than marks by a person who knows the work: writer and markers
may be the same model and share its blind spots. How well two markers agree was only sampled (the same
sources in 4 of 5 sampled tasks, 11 of 12 marks matched).
Nobody who wrote or marked a task ran The Brain's search on this corpus or saw a result of it. That
is a rule for agents, not something a test can show. 20 tasks are few. The first figures are in `docs/status.md` (M11-4).

**Fixed after the merge.** No question, query or mark is changed because of a result. An error of
fact (a link that names the wrong item) is corrected in a pull request of its own, with a dated line
here, and the task is marked anew.

**No questions across languages.** A query is in the language of the text it seeks. A question in
English about a text in Norwegian is left out, because the stand-in embedder of CI compares words,
not meaning, and could find it only by chance. Such tasks belong to a set for a real model, which is
the owner's choice; these tasks say nothing about that ability.
