# Synthetic GitHub REST fixtures (M05-1)

Every file here is synthetic: hand-written (generated once by a short script from made-up values)
in the shape of the GitHub REST API's decoded JSON bodies, and **not recorded from any real
account, organisation, repository or host**. Logins, team names, slugs and ids are invented
(`synthetic-user-1`, `synthetic-org`, ids such as 7 and 500); every URL is under `example.test`.

| File | Shape of |
| --- | --- |
| `repository_org_private.json` | `GET /repositories/{id}`: a private repository owned by an organisation (id 500) |
| `repository_user_private.json` | `GET /repositories/{id}`: a private repository owned by a user account (id 9) |
| `repository_org_private_fork.json` | `GET /repositories/{id}`: a private fork whose `parent` and `source` say `public` |
| `collaborators_affiliation_all.json` | `GET /repositories/{id}/collaborators?affiliation=all`: a direct collaborator (7), an outside collaborator (8), an owner (9), a member through a team (30), a member through the base permission (31) and a bot (40) |
| `teams.json` | `GET /repositories/{id}/teams`: team 10 with read, team 20 with a custom role and `pull: false` |
| `org_teams.json` | `GET /orgs/{org}/teams`: the organisation's tree. 1 is a root with children 10 and 15; 10 > 11 > 12 > 13; 15 > 16; 20 is a root with child 21 |

## `rest/` (M05-2)

The files under `rest/` are hand-written replay exchanges (`{"synthetic": true, "exchanges": [...]}`, loaded with
`brain.testing.fake_fetch.load_exchanges`) for the REST client tests, written once by a short script from made-up values in
the shape of the public GitHub REST documentation (`Link` pagination, `ETag`, rate-limit headers). Nothing is recorded from
GitHub or any other server; `api.github.com` appears only as a replayed host that no test reaches.

| File | Shape of |
| --- | --- |
| `listing_three_pages.json` | three pages of `GET /repositories/1001/collaborators?affiliation=all` joined by `Link` `next` |
| `listing_wrapped.json` | two pages of an object-wrapped listing (`{"total_count": n, "repositories": [...]}`) |
| `collaborators_run1.json`, `collaborators_run2.json` | the same two-page listing twice: page 1 unchanged (same ETag), page 2 one entry shorter |
| `object_repository.json` | `GET /repositories/1001` with an `ETag` |
| `redirect_other_origin.json` | a 307 from the API to `https://other.test/...`, which answers 200 |

## `sync/` (M05-3)

The files under `sync/` are hand-written replay exchanges in the same format as `rest/`, written once by a short script
from made-up values (organisations `synthetic-org` 500 and `synthetic-org-2` 600, repositories 1001 and up, users 7, 8,
9 and 40, teams 1 to 21; every repository link is under `example.test`). Nothing is recorded from GitHub, from any real account or from any other server.

| File | Shape of |
| --- | --- |
| `two_organisations.json` | the organisation checks and repository listings of two configured organisations, two pages each |
| `private_repository.json` | `GET /repositories/1001` (private), its collaborators (two pages; 40 without pull), its teams (10 with read, 20 without) and the organisation's team tree (1 > 10 > 11 > 12, 1 > 15, 20 > 21), then the tree and the teams once more, as team 10 has teams below it (M05-24) |

## `app/` (M05-5)

The files under `app/` are hand-written replay exchanges (`{"synthetic": true, "exchanges": [...]}`) for the GitHub App tests,
in the shape of the public GitHub REST documentation for `POST /app/installations/{installation_id}/access_tokens`. Nothing is
recorded from GitHub or any other server. The App id (1001), the installation id (2002) and the token
(`synthetic-installation-token-0001`, deliberately without any real token prefix) are made up. No private key is committed:
the tests generate RSA, EC and Ed25519 keys at run time (`tests/connectors/github/app_support.py`).

| File | Shape of |
| --- | --- |
| `mint_github.json` | a 201 from `https://api.github.com/app/installations/2002/access_tokens`: a token and an `expires_at` one hour after the tests' clock |
| `mint_ghes.json` | the same 201 from GitHub Enterprise Server, under `https://ghes.example.test/api/v3` |

## `files/` (M05-4)

The files under `files/` are hand-written replay exchanges in the same format as `sync/`, written once by a short script
from made-up values (organisation `synthetic-org` 500, repositories 1001 and 1002, users 7, 8, 70 and 80; every repository
link is under `example.test`). Nothing is recorded from GitHub, from any real account or from any other server. The Git
repositories of the M05-4 tests are not fixtures: each test builds its own synthetic repository with
`brain.testing.fake_git.make_repository` (author `Synthetic Author`, fixed dates).

| File | Shape of |
| --- | --- |
| `two_private_repositories.json` | `GET /repositories/{id}`, its collaborators and its teams for two private repositories with disjoint collaborators: 1001 (users 7 and 8) and 1002 (users 70 and 80), no teams |

## `threads/` (M05-8)

The files under `threads/` are hand-written replay exchanges in the same format as `sync/`, written once by a short script
from made-up values (organisation `synthetic-org` 500, repositories `alpha` 101 and `beta` 205, users `synthetic-user-1` to
`synthetic-user-5`; every `html_url` is under `example.test`). Nothing is recorded from GitHub, from any real account or from
any other server. The bodies carry `LEAK-CANARY-GH-*` strings for the no-leak tests.

| File | Shape of |
| --- | --- |
| `private_issue.json` | `GET /repositories/101`, `GET /repositories/101/issues/5` (two labels) and its three comments over two pages |
| `private_pull.json` | `GET /repositories/101`, `GET /repositories/101/pulls/6` (merged) and its three comments over two pages |
| `transferred_issue.json` | `GET /repositories/101` and `GET /repositories/101/issues/5` answering an issue whose `repository_url` names `beta`: an issue moved to another repository that kept the number |

## The synthetic organisation (M05-6)

`tests/connectors/github/org_fake.py` (the REST API, as a stateful model), `org_git.py` (the Git repositories, built at test
time with `brain.testing.fake_git`) and `kit_scenario.py` (the contract-kit steps) are not fixture files. Everything in them is
hand-written and synthetic, recorded from no account: organisations `synthetic-org` (500) and `synthetic-org-2` (600),
repositories 1001 to 1006 and 2001, made-up users, teams, threads and tokens.
