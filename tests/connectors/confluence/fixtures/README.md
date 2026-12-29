# Confluence connector fixtures (synthetic)

Every Confluence exchange the M06-2 tests replay is **hand-written and synthetic**. None was
recorded from any installation, and none holds real content, names, keys, users, groups or
credentials.

- The fixtures are built in code by `tests/connectors/confluence/server.py` (a synthetic site
  served through `brain.testing.fake_fetch.ReplayTransport`), so this directory holds no
  recorded files.
- `model.py` is a stateful model of the same site that the contract-kit and engine tests change;
  `server.py` and `model.py` are the only sources of exchanges.
- Hosts are under `example.test` (RFC 6761). Space keys, ids, titles, user keys, group names,
  file names, bodies and the token are invented; most carry a `CONF-CANARY-<n>` marker so the
  leak tests can find them.
- Shapes follow the public documentation, named here by title and version only:
  - "Confluence Data Center REST API", version 9.0.0 (content, content search, restrictions
    `byOperation`, spaces, groups and group members);
  - "Confluence Data Center REST API", version 9.1.1 (space permissions: the whole list,
    `anonymous` and `group/{groupName}`);
  - "Advanced searching using CQL" (fields `space`, `type`, `created`, `lastmodified`, the date
    format and `ORDER BY`).
