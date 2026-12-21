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
| `private_repository.json` | `GET /repositories/1001` (private), its collaborators (two pages; 40 without pull), its teams (10 with read, 20 without) and the organisation's team tree (1 > 10 > 11 > 12, 1 > 15, 20 > 21) |
