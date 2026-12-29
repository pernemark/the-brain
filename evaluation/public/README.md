# Public benchmark corpus (M11-2)

This is a recording of **public texts of other people**: parts of Apache Maven Resolver and Apache
Commons CSV, and part of Regulation (EU) 2016/679 in five languages. They belong to their authors.
**Whatever licence this repository gets does not cover anything under this directory**; each part
keeps the terms named in `SOURCES.toml` and below.

It is the corpus for the benchmark tasks of spec section 8. Its tasks are in `../tasks/` (M11-3,
written and marked by agents); nothing here was tuned for one.

## People

Names, logins, e-mail addresses, user keys and chat account ids are replaced by made-up ones (`Person 0001`,
`person-0001`, `person-0001@example.org`), the same person by the same ones throughout. Commit
authors are not recorded. In what people wrote (titles and texts of issues and pull requests,
tracker issues, comments and wiki pages), an owner on GitHub that is no organisation of the list in
`scripts/dev/corpus_rules.py` is taken for a person; the rule is not applied to the recorded files
of the repositories. Copyright lines in source files are kept, because the licence asks for it.

**This does not make anybody anonymous. People can still be found through the public issue keys:**
`MRESOLVER-...`, the issue and pull request numbers of the two repositories and the page ids of the
wiki are kept, and they lead to the public originals, where the authors are named. The same holds
for any quoted sentence. A replacement is made by rule from the names that the sources state, plus a
list found by looking through the output, so a name can have been missed.

## What is here

| Directory | What | Items |
|---|---|---:|
| `github/` | files of two repositories, one removed file, their first issues and pull requests of some months | 169 |
| `jira/` | issues `MRESOLVER-300` to `-331` that the mail archive has, with their comments | 80 |
| `confluence/` | pages of the space `MAVEN` about the resolver | 35 |
| `web/` | articles 12 to 31 in English, Swedish, Danish and Finnish, one page each | 81 (with a made-up index) |
| `files/` | the same articles in Norwegian, pages 45 to 57 of the EEA Supplement, one PDF each | 13 |

`SOURCES.toml` gives for each part the address, the version, the rule of the cut, the time of the
recording, the licence, the attribution, what was changed, and the size and digest of every file.
`manifest.toml` lists every link a result can cite.

### Where this differs from the obvious source

- **Tracker:** the ASF's Jira says in `robots.txt` that automated readers are not allowed, so it was
  not read.
- **Issues and pull requests:** the session that recorded was refused GitHub's API.
- Both were therefore rebuilt from the notices in the ASF's public mail archive
  (`lists.apache.org`). Titles, first descriptions and comments are there; comments of automated
  accounts, review comments on lines of code, attachments, states set later and links between issues
  are not.
- **Norwegian:** Lovdata disallows automated readers, so the official Norwegian text is taken from
  the EEA Supplement that the EFTA Secretariat publishes.

## Made up

- `access.toml`: who may see what. A reader without an account gets no groups, members, security
  levels or restrictions, so the rights of the replay are invented and **are no evidence about the
  permissions of any real installation** (M06-4 and M06-8 stay).
- In the replay (`tests/evaluation/public_fakes.py`): hosts under `example.test`, the index page of
  the web site, ids of organisations, users and projects, dates, and commit ids (the originals are
  named in `manifest.toml` and `SOURCES.toml`).

## Licences and notices

- **Apache-2.0** for the code and documents of the two repositories; the `LICENSE` of each, and the
  `NOTICE` where the repository has one, are kept in its `tree/`. Changed here: people's names, logins and addresses.
- **Issues, pull requests, tracker and wiki pages** are public contributions to Apache projects.
  No licence is stated for each text. Copyright stays with the contributors.
- **Regulation (EU) 2016/679:** © European Union, 1998-2026. Source: EUR-Lex and the Publications
  Office. Reuse is allowed with the source named (Commission Decision 2011/833/EU); the Publications
  Office states CC BY 4.0 (<https://creativecommons.org/licenses/by/4.0/>) for the editorial content
  of its pages. EUR-Lex asks its callers whether they are a browser, so its own legal notice was not read. Changed here:
  cut into one plain page for each article. Only the text in the Official Journal is authentic.
- **Norwegian text:** © EFTA Secretariat. "Reproduction is authorised, provided the source is
  acknowledged, save where otherwise stated." Source: EEA Supplement to the Official Journal of the
  European Union No 46, 19.7.2018. Official texts of laws have no copyright in Norway
  (Copyright Act, section 14).

## Recording again

`scripts/dev/corpus_record.py` is run by hand, never by CI or a test, and is in no image:

```bash
uv run python scripts/dev/corpus_record.py --cache <outside the repository> --out evaluation/public
```

It reads public addresses without credentials, one request at a time, obeys `robots.txt` and
`Retry-After`, and stops at a page that asks for a browser. `--cache` keeps raw answers, which name
people: keep it outside the repository and delete it. `--names` takes the list of names found by
looking through the output; without it those names stay, so **look through the output before it is
committed**. Sources without a pinned version (the archive, the wiki) can have moved on; the
recorder then says which part changed. It does not write `README.md`, `access.toml` or
`manifest.toml`.
