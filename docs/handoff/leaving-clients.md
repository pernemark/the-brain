# M12-109: clients that connect and leave at once (summary, 26 December 2026)

- Known already in `docs/work/M12-98.md` (out of scope): such clients can stop the read API. Availability only: no leak and no change of rights was seen. High if an untrusted client reaches the port; until it is cured, ports belong on a trusted network or behind a proxy that bounds the rate of new connections.
- Likely cause, not proven: the default queue for new connections. M13-36 and M13-37 cured the same at the two MCP ports. The read API, `/metrics` and the console's own port still have the default.
- The first trial of the cure was invalid (the setting was never in effect). Repeat it first and check that it is in effect, then measure the other listeners, then decide: listener, proxy, or both.
- Then: the same constant at every listener readers use (`brain.core.http_reads`), the rule `listeners` in `tests/test_architecture.py`, a rate in both proxy examples, and the wording in `m12-98-wording.patch`.
- Branch name `m12-109-leaving-clients-work-files`. M12-110 is reserved for the credential directory that hangs (see `notes.md`, "After #810"), only if it is worth an item.
