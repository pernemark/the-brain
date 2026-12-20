@AGENTS.md

## Before merging

- No `Agent review (<model>): PASS <sha>` comment for the pull request's current head commit means no merge.
- Your own check, green CI and passing tests are not a `PASS`.
- Any push after a `PASS` needs a new review.
- Squash merge only, matched to the reviewed head commit. Never `--auto`, never `--admin`, never an approving review.

## Status

- Agents set **Implemented** only. Never write **Integration verified** or **Production ready**, and never mark a gate passed.
- Update `docs/status.md` with every merge.

## Public repository

- This repository is public. Never commit anything from a private repository, a company system or a real company document, and never name one.
- Fixtures are synthetic or from public sources, and labelled so.
