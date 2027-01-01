# ADR 0005: Operator MCP server

Status: accepted.

## Context

The owner decided on 2026-12-24 that everything one can do with The Brain can be done over MCP, reading and writing, and that whatever can be done on the command line is part of it (spec amendment of that date). The MCP server of M10-7 reads content for callers. Operators have the console (ADR 0004) and a set of commands. `docs/work/M13-plan.md`, part two, holds the plan and the table of every command and action.

An MCP client is a language model. It reads text from sources, which anybody who can write in a source controls, and it may obey it. So the question is not only who holds the credential, but what a model that has been talked into something can do with it.

## Decision

1. **An endpoint of its own on the operator listener.** `POST /mcp` in the console's process (`python -m brain.worker.console`). The reading server (`brain.mcp`) does not change and gets no writing tool. It cannot get one by accident: `brain.mcp` imports no `brain.operations`, and `brain.operations` imports no `brain.api` (ADR 0003).
2. **The code is in `brain.operations`.** No new package. The rule `mcp-sdk` of ADR 0003 gets one more place, the modules `brain.operations.mcp_*`, and `mcp-client` applies to them. M13-15 changes ADR 0003 and `tests/test_architecture.py` together.
3. **A token and an identity of its own.** The secret file `operator_mcp_token` and the service identity `operator-mcp`, checked as the console's are (ADR 0004, decision 3). Each token opens its own door only: the console's token is refused at `/mcp`, and this one at `/api` and `/metrics`. Without the file the endpoint refuses everything. When both files hold the same token the endpoint refuses everything too.
4. **A tool call is one request to the operator API inside the process,** as in the reading server. The call carries a mark that it came over MCP, which no request from outside can set or remove.
5. **Three kinds of action,** decided by the server, in one pure table:
   - **reading:** answered at once;
   - **direct:** carried out at once. It writes a draft that no person has confirmed yet, repeats what a person has confirmed, or takes something away that can be given back. Nothing direct leads to a deletion, not even later;
   - **with a person:** it sends a credential, widens what somebody can see, makes the platform read from a new address, cannot be undone or leads to a deletion, or holds up the platform for long. Over MCP it is stored as a request and nothing else happens.

   An action that is not in the table is refused.

   **Settings that a person has written or confirmed are never changed directly over MCP,** whether the source is on or off. What nobody has confirmed yet, the client may change; what a person has confirmed, only a person changes. A mark at the source says that no person has touched it yet; it goes with the first use by a person and never comes back. "Off" alone does not do: a client could switch a source off, change its address, and have a credential that was typed for the old address sent to the new one.
6. **A person confirms in the console, signed in with the console's token.** The page shows what the server will do, from the server's own data. A request is bound to the exact settings (their digest) and cannot be changed after it was made. The confirmation carries the digest that the page showed, and every step compares it again under the row lock before it does anything; when the source has changed meanwhile, nothing more happens. The database itself refuses a confirmation by the identity that asked, and lets no request out of a finished state, a rejected one included.
7. **No link is given out.** The tool answers with a number, "request 42, under Requests in the console". The page lists the waiting requests by itself.
8. **Credentials are typed on that page** and go from the browser to the console's route that stores them. No tool has an argument for a secret.
9. **Heavy work is a queued request.** The worker does what needs the index; a process with the purge's rights, the request runner, does the purge, the bucket check and the making of the bucket. The console's process gets the right to queue, not the rights of the work.
10. **Tool annotations** (read-only, destructive) are set truthfully. They help a client ask its user. Nothing here relies on them.

**Amendment 2026-12-26 (M13-36).** The endpoint has a port of its own, `BRAIN_OPERATOR_MCP_HTTP_PORT`, in the same process; without the setting there is no operator MCP server. Clients that open connections without end stopped the console while the two shared a port, and no bound can tell them from a person there. The port of the endpoint takes at most 64 connections, one request each, and has no other path; the console's port has no `/mcp`. So, where this record names the operator listener:

- decision 1: the endpoint is on this second listener of the console's process, not on the operator listener;
- "Where the endpoint may be reached": in the same places, loopback or an internal network, at its own port. A client needs no way to the console's;
- the first consequence: this listener is not for the internet either;
- "What this supersedes": the surface of those commands is on this listener.

## Reasons

- **Why not a second step with a value from the server.** A tool that answers "repeat this with the code X to go on" protects against a slip and a race. The model reads the code and can send it, so it does not protect against a model that obeys hostile text. The digest that a caller must send back serves that smaller purpose and stays.
- **Why a second token.** The client keeps its token in a file on somebody's machine, and a client with a shell can read that file. With the console's token there it could call the console's API and confirm for itself.
- **Why no link.** Somebody who has learned to type the console's token at an address from a chat will type it at any address from a chat. Hostile text can put one there.
- **Why the console's process and not a third one.** The locks that protect a credential that is being stored are partly in that process's memory (`docs/work/M12-62.md`), and there may be one such process only.
- **Why no waiting for the choice of caller authentication.** That choice is about callers who read content. The operator's token exists already.

## Defaults taken

None blocks anything. The owner can change each later.

| Question | Decision | Reason |
|---|---|---|
| Which actions need a person | Twelve, listed in `docs/work/M13-plan.md`, part two | The reasons of decision 5; the plan gives the one for each |
| Is that the owner's decision | No, a default; the owner can take an action out. There is no setting for it | It is the one thing that holds when the model is misled |
| Whether retiring a collection needs a person | Yes | The scheduled purge deletes a retired collection for good after the retention window, which can be one day. That is no notice that somebody has to see |
| How long a request waits | 24 hours | Long enough for a person, short enough that nobody confirms something forgotten |
| How long requests are kept | For good, as sync runs are | They are the record of who asked and who confirmed |
| Where the endpoint may be reached | Where the console may: loopback or an internal network | It has the console's listener |

## Consequences

- Twelve actions need a click by a person. A client that nobody watches can prepare them and not finish them.
  *Note 2027-01-01 (M12-111):* thirteen. Removing earlier revisions of an item deletes for good and needs one too; the
  decision table above and `docs/work/M13-plan.md` are read with that.
- **A client that runs on somebody else's servers cannot reach the endpoint,** since the operator listener is not for the internet. A client on the operator's machine or in the internal network can.
- What the tools answer goes to the client and to the provider of its model: names of sources, their settings and addresses, names of collections, counts and error classes. No credential does.
- **The right to delete stored copies is held all the time.** Today a process has it only while the scheduled purge or a command runs. The request runner always runs, so whoever takes it over has that right at any moment. It has no listener and takes nothing but the rows of its own actions. It is also one more process with its memory. A deployment that does not want it leaves the runner out; the purge and the work on the bucket are then the schedule's and the command line's, and a request for them ends after 24 hours. *Corrected 2026-12-25:* the runner is off until an owner switches it on, with one replica in the overlay (`docs/work/M13-22.md`, decision 4). Only from then on is that right held all the time.
- **A console that was taken over can do more than today:** it can queue a purge or a repair of the bucket's records as if a person had confirmed it, and switch on a disabled identity.
- Two names for one role: `operator` is a person at the console, `operator-mcp` a client. The records tell them apart, not who the person is (ADR 0004, "Consequences").
- Whoever has a shell on the machine that runs the platform is an operator anyway, a coding agent there included.
- A model that may drive the browser in which the operator is signed in can confirm. No server can tell. The documentation says not to allow it.

## What this supersedes

ADR 0004, decision 2 ("never by the read API or the MCP server"), holds for the reading MCP server. `docs/work/M12-7.md`, `M12-8.md`, `M12-5.md`, `M12-3.md`, `M12-4.md`, `M08-9.md`, `M12-6.md`, `M12-32.md` and `M13-7.md` say of their commands that they have no surface but the command line. From the items of part two they have this one, on the operator listener. The commands stay as they are.
