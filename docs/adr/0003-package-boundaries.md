# ADR 0003: Package boundaries

Status: accepted.

## Decision

1. `brain.connectors.<id>` imports the core only through `brain.core.connector_api`, and never another connector.
2. Only `brain.permissions` decides who may see content. `search`, `api` and `core` ask it; they never compute access themselves.
3. `brain.core` imports nothing from `connectors`, `search`, `extraction` or `api`.
4. Pure rule modules (`*_policy.py`, `*_calc.py`) do no I/O.
5. External services (storage, embeddings, identity, source systems) are used through adapters defined in `brain.core` with an in-memory fake in `brain.testing`.

`tests/test_architecture.py` enforces 1 to 3 by scanning imports.

## Reasons

A new source type must add a package without touching the core. A single place for access decisions makes the permission suite meaningful: if any other module decides access, the suite proves nothing.
