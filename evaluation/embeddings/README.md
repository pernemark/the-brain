# Embedding evaluation on English and Nordic text

Spec section 4 says "Embeddings evaluated on English and Nordic text". This directory holds the
evaluation sets; `src/brain/evaluation/embedding_*.py` runs them against an embedding service.
It measures the model alone, through the one embeddings port: no search index, no hybrid ranking,
no chunking. Sets hold no credentials, no company content and no name of a real person.

## A set

A directory with `set.toml` and `tasks/` (M11-1 task files, see `evaluation/README.md`):

- `format = 1`, `corpus` (as in the tasks), `origin` (`"synthetic"` or `"public-corpus"`).
- `[[documents]]`: 1 to 2000 tables with `link` (unique, a normal http(s) link), `language` and
  `text` (1 to 8192 characters, not blank, no control character but newline and tab).
- `[query_languages]`: for every task id, an array with one language per query, in order.
- Languages are `en`, `sv`, `nb`, `nn`, `da`, `fi`, `is` (BCP 47 primary subtags).
- A task may not have `forbidden` links or query `filters`; every essential link is a document.

## Rules in a sentence each

1. The evaluation is the M11-1 harness over a retriever that ranks the set's documents by vector.
2. Every document is embedded once, whole (never truncated), then each query is embedded and all
   documents are ranked: score is cosine (`math.fsum`), ties broken by link. Exact, no index.
3. A figure counts pairs: one query and one essential source of its task. A pair is a hit at 1, 3
   or 10 when the essential link is among the first 1, 3 or 10 links. Cells are query language by
   document language; totals are per query language, monolingual and cross-lingual.
4. The report is reported, never gated: counts only, the 80% figure shown for information, no
   verdict. A failed query counts as no hits and is listed.
5. A report names the model space (model, version, dimension, key), never a prefix, the endpoint or
   a credential reference, and holds no document or query text.

## Run it against a configured service

The settings are the embeddings settings of the platform (`BRAIN_EMBEDDINGS_*`; the credential, if
any, is a secret file named by `BRAIN_EMBEDDINGS_CREDENTIAL_REF`). Then:

```bash
python -m brain.evaluation.embedding_main evaluation/embeddings/synthetic-nordic OUT_DIR
```

`OUT_DIR` must exist and hold none of `run.json`, `embeddings.json` and `embeddings.md`, which it
writes. Exit 0: no query failed. Exit 1: a query failed. Exit 2: usage, set, settings or service
error (the message is fixed text). The entry point never evaluates the fake as a model.

## The synthetic set

`synthetic-nordic/` is original text written for this repository about an invented town, in
English, Swedish, Norwegian (bokmal), Danish and Finnish, with hard cases named in task notes:
false friends across Scandinavian languages, compounds, Finnish inflection, spelling variants and
a cross-lingual pair that shares no word. Its language may contain mistakes and it is not a model
benchmark. It tests the machinery. Run with the fake embedder (feature hashing), its figures
measure word overlap only. Links use `example.org`.

Evaluating a real model on public Nordic text waits for the public benchmark corpus (M11-2) or is
the deployment's own set (`origin = "public-corpus"`).
