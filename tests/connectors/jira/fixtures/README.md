# Synthetic Jira payloads (M06-5, M06-6)

Every file here is hand-written and synthetic. None is recorded from, or copied out of, any Jira
installation. Names, keys and ids are invented; links use the reserved host `jira.example.test`
(RFC 2606). The shapes follow the public "Jira Server platform REST API reference" (version 9.12):
the permission scheme with its permissions expanded, one project role with its actors, and whole
comments with and without `visibility`.

## M06-6

The client and sync tests build their payloads in code (`tests/connectors/jira/server.py`), also
synthetic and hand-written: invented project keys, issue keys, user keys, usernames and group names,
canaries `JIRA-CANARY-<n>`, the reserved hosts `jira.example.test` and `elsewhere.example.test`, and
the token `JIRA-CANARY-0-synthetic-token`, which is no credential. The shapes follow the public
"Jira Software Data Center REST API Reference" (version 10.0) and the "Jira Server platform REST API
reference" (version 9.12): search results, projects, permission schemes, issue security level
schemes, project roles, the role list, group members, users and comments.
