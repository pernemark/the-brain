# ADR 0004: Operator console

Status: accepted.

## Context

The owner asked for a user interface to add sources, check the last sync, remove sources and handle the authorization to them. The operator's paths so far are a command-line tool (M12-8) and a metrics endpoint (M12-1). `docs/work/M13-plan.md` holds the plan; milestone M13 is the spec amendment of 2026-12-22.

## Decision

1. **A static page over a JSON API.** The console is static HTML, CSS and JavaScript in the package, over JSON routes under `/api`. No web framework, no build step, no package manager and no runtime dependency is added. The page loads nothing from another origin, inserts every value as text and never as HTML, and is served with a strict `Content-Security-Policy` (own origin only, no inline script or style, no framing).
2. **Its own listener.** The console is part of the service image and is served by the operator app of M12-1 on the operator listener (loopback by default), never by the read API or the MCP server. The code lives in `brain.operations`; the process is composed in `brain.worker`, because a dry run needs the registered connectors (ADR 0003).
3. **Operator authentication.** Every `/api` request carries a bearer token in the `Authorization` header and passes M12-1's operator check, which is reused and not repeated: an authenticated `service` caller, listed in `BRAIN_OPERATOR_IDENTITIES`, whose service identity is enabled in the catalog. The first authenticator compares the token with the secret file `operator_token`. It is one adapter behind `CallerAuthenticator` (D7), so a deployment can supply another. Only the page's static files and `/healthz` answer without a token, and they hold no data.
4. **No cookies.** The page keeps the token in memory and sends it as a header. It is never in a cookie, browser storage or a URL. A request forged from another site therefore carries no authority, and there is no session to fixate or steal. Reloading the page asks for the token again.
5. **Credential entry is write-only.** A credential typed into the console is stored as a file in `BRAIN_SOURCE_SECRETS_DIR`, a writable directory apart from the read-only `BRAIN_SECRETS_DIR`. It is never returned, logged, put in the database or in an environment variable. Request-validation errors on these routes carry fixed text, because a framework's default error repeats the input. Unset, the console accepts no credential.
6. **The name carries the source.** An entered credential is named `ui.<source-id hex>.<field>`. The engine reads such a name only from that directory and only for the source in the name; it reads no other name from it. The operator's binding (M12-7) still decides: an entered credential is unreadable until the operator approves it for the current configuration, and a change of the configuration voids the approval.
7. **The console grants nobody access to content.** Who may see content comes from the source (D1, D5).
8. **Look and motion.** The owner asked on 2026-12-22 to "use UI styles from the added repo": the public repository `pernemark/playbooks`, `ui-transitions/`, read at commit `c732510`. That repository has no licence file; its styles are used here because the owner asked for it. The console takes its colour tokens, easing curves, card, button and header look, dark palette and a few named transitions; `docs/work/M13-plan.md`, "Look and motion", lists them and binds M13-7. The styles are copied into the package and adapted to decision 1: no external font or asset, no inline style or script, no `innerHTML`, and the playbook's reduced-motion rule. The console does not depend on that repository.

## Defaults taken

On 2026-12-22 the owner asked, as relayed by the orchestrating session, that the agents decide open questions of M13 instead of waiting. These six are decided that way. The owner can change any of them later; none is an owner gate.

| Question | Decision | Reason |
|---|---|---|
| What "authorization to sources" means | The credentials the platform reads a source with | Who may see content comes from the source (D1, D5) |
| Credentials entered in the browser | Yes, when `BRAIN_SOURCE_SECRETS_DIR` is configured; otherwise the operator places secret files | It is what makes adding a source possible without shell access, and a deployment can leave it off |
| Operator sign-in | One shared token in the secret file `operator_token` | It fails closed and needs no identity service; another adapter can replace it |
| What remove does | Hide at once, purge later under the retention rule (M12-6); the name stays taken | D13 separates the two, and a mistaken removal destroys no stored copy at once |
| Where the console may be reached | Loopback or an internal network, with TLS from the deployment's proxy | The listener has no request limit before authentication |
| Fonts | None loaded and none bundled; the playbook's fonts when installed, else system fonts | No request to another host, and no font licence in the repository |

## What this supersedes

Merged and open work files say that bindings and onboarding have no HTTP surface (`docs/work/M12-7.md` scope and criterion 8, `docs/work/M12-8.md` scope) and that the operator app has exactly the routes `/metrics` and `/healthz` (`docs/work/M12-1.md` decision 1 and criterion 7). From M13-5 and M13-6 these hold with one exception: the console routes on the operator listener. They hold unchanged for the read API and MCP. The architecture rule `secret-bindings-write` stays; M13-4 gives source removal in the core the right to unbind.

## Reasons

- The console has three views and one kind of user. A framework would add a build chain, a second language's dependency audit and a larger attack surface for no gain.
- A header token removes the CSRF problem instead of mitigating it. The cost is typing the token again after a reload.
- Files keep one secret mechanism in the platform: the engine's reader, its bounds and its redaction apply to entered credentials as well. A database column would put secret values in backups and in every role that can read the table.
- A separate directory keeps the platform's own secrets on a read-only mount, and lets the worker mount the entered ones read-only.

## Consequences

- One shared token identifies the operator role, not a person: the log cannot name who acted. Named operators or OIDC need another authenticator and a later item.
- The operator listener has no request limit before authentication (M12-1). The token has at least 32 characters, so guessing a random one is not practical, but the listener stays on loopback or an internal network, and TLS comes from the deployment's proxy.
- The console and the worker share a volume. A deployment that does not want this leaves the directory unset and supplies secret files itself.
- Files in the directory are plain text at rest, as every mounted secret file is. Deleting one does not erase the medium; rotating the credential at its source is the revocation.
- A typed credential is masked on screen but exposed to the accessibility tree, so a screen reader may read it aloud where others can hear it (added 2026-12-23, PR #347 reviews). Accepted: software that reads that tree already runs as the operator, and the value is there only until it is sent or cleared. M13-12 adds a hint at the field, tied to it with `aria-describedby` (`docs/work/M13-9.md`, decision 6).

## Amendments

### 2026-12-22 (M13-9)

- The page's static files are in `src/brain/console/`, a directory that holds no Python and is no package. Decision 2 stands for the code: routes and access checks are in `brain.operations`, the process in `brain.worker`. The page needs no route to be built and tested, so it does not wait for the package that M12-1 creates.
- "Look and motion" of `docs/work/M13-plan.md` (decision 8) now binds M13-9, which builds the page. M13-7 serves it. The exact JSON of the API is in `docs/work/M13-9.md`.

### 2026-12-24 (ADR 0005)

- The console's listener also serves an MCP endpoint for operators, with a token and an identity of its own (ADR 0005). Decision 2 ("never by the read API or the MCP server") holds for the MCP server of spec section 4, which reads content for callers.
- The console gets a page of requests that were made over MCP and wait for a person. A credential is typed there as in the form: decisions 4 to 6 hold unchanged.
