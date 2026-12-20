# ADR 0001: Stack and layout

Status: accepted.

## Decision

- **Python 3.12+** with FastAPI, `uv` for dependencies, `ruff` and `mypy --strict`, `pytest`.
- **PostgreSQL** for the catalog, permissions, relations, sync cursors and the durable job queue (`FOR UPDATE SKIP LOCKED`). No separate broker.
- **S3-compatible** object storage behind an adapter; **OpenSearch** and **Zoekt** for search, both rebuildable from the catalog and content store.
- Layout: `src/brain/{core,permissions,connectors/<id>,extraction,search,api,testing}`, `tests/<area>/`, `migrations/`.

## Reasons

Search, parsing and embeddings run in engines written in Java, Go, C++ and CUDA. The Python layer orchestrates them and spends its time waiting on networks and databases, so the language is not the bottleneck. Docling and most embedding and evaluation tooling exist only in Python. A hot spot found by measurement may move to Go or Rust later behind the same interfaces.

## Consequences

- One language for the service, connectors and tooling.
- No broker, cache or object-store product beyond spec section 4 without a spec amendment.
