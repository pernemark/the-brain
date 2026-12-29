"""Records the public benchmark corpus into ``evaluation/public`` (M11-2 decision 6).

Run by hand, never by CI or a test, and in no image::

    uv run python scripts/dev/corpus_record.py --cache /tmp/corpus-cache --out evaluation/public

``--names`` takes a file, kept outside the repository, of the names that only the look-through of
the output finds (people whom no record names as author or sender); without it they stay.

It reads public addresses without credentials and takes no option for one. ``--cache`` keeps the
raw answers, which name people, and must lie outside the repository. A second run over the same
cache or the same pinned sources gives the same files and says which part has moved on.
``README.md``, ``access.toml`` and ``manifest.toml`` of the corpus are not the recorder's.
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
import tempfile
import tomllib
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import corpus_regulation
import corpus_rules as rules
import corpus_sources
from corpus_fetch import Fetcher
from corpus_people import People
from corpus_write import Part, write

REPOSITORY = Path(__file__).resolve().parents[2]
FORK = re.compile(r"github\.com/([\w-]+)")
HOME_PAGE = re.compile(r"people\.apache\.org/~[\w-]+")
GIST = re.compile(r"gist\.github\.com/[\w./-]+")
USER_KEY = re.compile(r'(ri:(?:userkey|username|account-id)=")(?!synthetic-key-|person-)[^"]*"')

MAIL_NOTE = (
    "Read from the ASF's public mail archive (lists.apache.org), which carries the tracker's "
    "notices, not from {from_}: {why}. Titles, first descriptions and comments only; comments "
    "of automated accounts, review comments on lines of code, attachments and links between "
    "issues are not there. Every person's name, login, address and chat account id is replaced "
    "by a made-up one."
)
NO_LICENCE = "public contributions to an Apache project; no licence is stated for each text"
EU = (
    "European Union legal text; reuse allowed with the source named (Commission Decision "
    "2011/833/EU; CC BY 4.0, as the Publications Office states for its pages)"
)
EFTA = (
    "official text of a law (no copyright in Norway, Copyright Act section 14); the EFTA "
    "Secretariat allows reproduction with the source named"
)


def _owner(match: re.Match[str]) -> str:
    """An owner on GitHub that is no known organisation is taken for a person."""
    owner = match[1]
    if owner.startswith("person-") or owner.casefold() in rules.ORGANISATIONS:
        return match[0]
    return "github.com/person"


def prose(people: People, text: str) -> str:
    text = USER_KEY.sub(r'\1synthetic-key-unknown"', people.scrub(text, prose=True))
    text = GIST.sub("gist.github.com/person/gist", text)
    return HOME_PAGE.sub("people.apache.org/~person", FORK.sub(_owner, text))


def as_json(value: Any) -> bytes:
    return (json.dumps(value, ensure_ascii=False, indent=1) + "\n").encode()


def record(fetcher: Fetcher, cache: Path, work: Path, names: list[str]) -> list[Part]:
    people = People()
    for name in names:
        people.know(name=name)
    clones = {r.name: corpus_sources.clone(r.name, cache) for r in rules.REPOSITORIES}
    for path in clones.values():
        corpus_sources.learn_authors(path, people)
    threads = {r.name: corpus_sources.threads(fetcher, r, people) for r in rules.REPOSITORIES}
    tickets = corpus_sources.tickets(fetcher, people)
    pages = corpus_sources.wiki_pages(fetcher, people)
    parts = [*_github(people, clones, threads), _jira(people, tickets), _wiki(people, pages)]
    return [*parts, *_regulation(fetcher, work)]


def _github(
    people: People, clones: dict[str, Path], threads: dict[str, list[dict[str, Any]]]
) -> list[Part]:
    parts = []
    for repo in rules.REPOSITORIES:
        clone = clones[repo.name]
        where = f"github/{repo.name}"
        files = {}
        for path, text in corpus_sources.files_at(clone, repo.commit, repo.prefixes).items():
            cleaned = people.scrub(text, prose=path.endswith(".md"), mentions=False)
            files[f"{where}/tree/{path}"] = cleaned.encode()
        version = f"commit {repo.commit}"
        rule = "the files under: " + ", ".join(repo.prefixes) + " (binary files left out)"
        if repo.name == "maven-resolver":
            path, before, text = corpus_sources.removed_file(clone, repo.commit, repo.prefixes)
            files[f"{where}/removed/{path}"] = people.scrub(text, prose=False).encode()
            version += f"; the removed file as of commit {before}"
        parts.append(
            Part(
                name=f"{repo.name} code",
                directory=where,
                address=f"https://github.com/apache/{repo.name}",
                version=version,
                rule=rule,
                licence="Apache-2.0",
                attribution=f"Apache {repo.name}, The Apache Software Foundation",
                changed="Names, logins and addresses of people replaced by made-up ones, "
                "copyright lines kept; commit authors and history not recorded.",
                files=files,
            )
        )
        records = {}
        for thread in threads[repo.name]:
            value = {
                "number": thread["number"],
                "kind": thread["kind"],
                "title": prose(people, thread["title"]),
                "body": prose(people, thread["body"]),
                "comments": [
                    prose(people, text) for _, text in sorted(thread["comments"].items(), key=_num)
                ],
            }
            records[f"{where}/threads/{thread['number']}.json"] = as_json(value)
        parts.append(
            Part(
                name=f"{repo.name} issues and pull requests",
                directory=f"{where}/threads",
                address=f"{rules.LISTS}?list=issues&domain={repo.mail_domain}",
                version=f"the months {repo.months[0]} to {repo.months[1]}",
                rule=f"the first {repo.threads} threads by number opened in those months, "
                "without those of bots and dependency bumps",
                licence=NO_LICENCE,
                attribution=f"contributors to Apache {repo.name}",
                changed=MAIL_NOTE.format(
                    from_="GitHub's API", why="the recording session was refused that API"
                ),
                files=records,
            )
        )
    return parts


def _num(item: tuple[str, str]) -> int:
    return int(item[0])


def _jira(people: People, tickets: list[Any]) -> Part:
    records = {}
    for ticket in tickets:
        value = {
            "key": ticket.key,
            "summary": prose(people, ticket.summary),
            "description": prose(people, ticket.description),
            "type": ticket.fields.get("Issue Type", ""),
            "resolution": ticket.fields.get("Resolution", ""),
            "comments": {
                ident: prose(people, text)
                for ident, text in sorted(ticket.comments.items(), key=_num)
            },
        }
        records[f"jira/{ticket.key}.json"] = as_json(value)
    keys = rules.JIRA_KEYS
    return Part(
        name="tracker",
        directory="jira",
        address=f"{rules.LISTS}?list=issues&domain=maven.apache.org",
        version=f"the months {rules.JIRA_MONTHS[0]} to {rules.JIRA_MONTHS[1]}",
        rule=f"the issues {rules.JIRA_PROJECT}-{keys.start} to -{keys.stop - 1} whose creation "
        "is in those months",
        licence=NO_LICENCE,
        attribution="contributors to Apache Maven Resolver",
        changed=MAIL_NOTE.format(
            from_="the ASF's Jira", why="its robots.txt disallows automated readers"
        ),
        files=records,
    )


def _wiki(people: People, pages: list[dict[str, Any]]) -> Part:
    records, versions = {}, []
    for page in pages:
        above = [found["id"] for found in page.get("ancestors", [])]
        value = {
            "id": page["id"],
            "title": prose(people, page["title"]),
            "ancestors": above,
            "version": page["version"]["number"],
            "body": prose(people, page["body"]["storage"]["value"]),
        }
        records[f"confluence/{page['id']}.json"] = as_json(value)
        versions.append(f"{page['id']}@{page['version']['number']}")
    return Part(
        name="design documents",
        directory="confluence",
        address=f"{rules.CWIKI}/content/search",
        version="page@version " + " ".join(versions),
        rule=f"the pages of the space {rules.SPACE} where " + " or ".join(rules.WIKI_SEARCHES),
        licence=NO_LICENCE,
        attribution="contributors to the Apache Maven wiki",
        changed="Title, storage body, ancestors and version kept of each page; every person's "
        "name, login, address and user key replaced; attachments and comments not recorded.",
        files=records,
    )


def _regulation(fetcher: Fetcher, work: Path) -> list[Part]:
    pages = {}
    for short, language in rules.LANGUAGES.items():
        accept = {"Accept": "application/xhtml+xml", "Accept-Language": language}
        found = corpus_regulation.articles(fetcher.get(rules.ACT, accept), rules.ARTICLES)
        for number, page in found.items():
            pages[f"web/{short}/art-{number}.html"] = page.encode()
    supplement = work / "supplement.pdf"
    supplement.write_bytes(fetcher.get(rules.SUPPLEMENT))
    scans = {}
    for number in range(rules.NORWEGIAN_PAGES[0], rules.NORWEGIAN_PAGES[1] + 1):
        out = work / "page.pdf"
        corpus_regulation.cut(supplement, number, number, out, work)
        fixed = re.sub(
            rb"/ID \[.*?\] ?(?=/|>>)", b"/ID [<00> <00>] ", out.read_bytes(), flags=re.DOTALL
        )
        scans[f"files/eea-supplement-46-2018-page-{number}.pdf"] = fixed
    span = f"articles {rules.ARTICLES.start} to {rules.ARTICLES.stop - 1}"
    return [
        Part(
            name="regulation, English, Swedish, Danish, Finnish",
            directory="web",
            address=rules.ACT,
            version="Regulation (EU) 2016/679 as published in OJ L 119, 4.5.2016",
            rule=f"{span}, one page each, in {', '.join(rules.LANGUAGES)}",
            licence=EU,
            attribution="European Union, Publications Office; source: EUR-Lex / Cellar",
            changed="Cut into one plain HTML page for each article; markup of the Official "
            "Journal, recitals, signatures and footnotes left out.",
            files=pages,
        ),
        Part(
            name="regulation, Norwegian",
            directory="files",
            address=rules.SUPPLEMENT,
            version="EEA Supplement No 46, 19.7.2018",
            rule=f"pages {rules.NORWEGIAN_PAGES[0]} to {rules.NORWEGIAN_PAGES[1]} ({span}), "
            "one PDF for each page",
            licence=EFTA,
            attribution="EFTA Secretariat, EEA Supplement to the Official Journal",
            changed="Pages cut out of the supplement; the file identifier set to zero.",
            files=scans,
        ),
    ]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="record the public benchmark corpus")
    parser.add_argument("--cache", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument(
        "--names",
        type=Path,
        help="names that no source states but a look-through found, one a line; never committed",
    )
    args = parser.parse_args(argv)
    cache = args.cache.resolve()
    if cache.is_relative_to(REPOSITORY):
        parser.error("--cache holds names of people and must lie outside the repository")
    if args.names is not None and args.names.resolve().is_relative_to(REPOSITORY):
        parser.error("--names holds names of people and must lie outside the repository")
    names = [] if args.names is None else args.names.read_text(encoding="utf-8").splitlines()
    cache.mkdir(parents=True, exist_ok=True)
    before = _previous(args.out)
    with tempfile.TemporaryDirectory(dir=cache) as work:
        parts = record(Fetcher(rules.HOSTS, cache), cache, Path(work), names)
    moved = write(args.out, parts, before, datetime.now(UTC), _clear)
    for name in moved:
        print(f"moved on since the last recording: {name}")
    total = sum(len(data) for part in parts for data in part.files.values())
    print(f"{sum(len(p.files) for p in parts)} files, {total} bytes")
    return 0


def _previous(out: Path) -> dict[str, Any]:
    path = out / "SOURCES.toml"
    return tomllib.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}


def _clear(out: Path) -> None:
    for name in ("github", "jira", "confluence", "web", "files"):
        shutil.rmtree(out / name, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
