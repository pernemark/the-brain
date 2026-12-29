"""Each source of the public corpus, fetched and read into records. Nothing is written to the
repository here; what comes back still names people."""

from __future__ import annotations

import json
import os
import re
import subprocess
from collections.abc import Iterator
from email.message import Message
from pathlib import Path
from typing import Any
from urllib.parse import quote

import corpus_mail
import corpus_rules as rules
from corpus_fetch import Fetcher
from corpus_people import People

TRAILER = re.compile(r"(?im)^\s*(?:signed-off-by|co-authored-by|reviewed-by):\s*([^<\n]+)<([^>]*)>")


def git(directory: Path, *args: str) -> bytes:
    """Git without the caller's configuration, so that no credential helper is asked."""
    kept = ("PATH", "HTTPS_PROXY", "SSL_CERT_FILE", "GIT_SSL_CAINFO")
    env = {name: os.environ[name] for name in kept if name in os.environ}
    env |= {"HOME": "/nonexistent", "GIT_CONFIG_NOSYSTEM": "1", "GIT_TERMINAL_PROMPT": "0"}
    command = ["git", "-c", "core.quotepath=false", "-C", str(directory), *args]
    return subprocess.run(command, env=env, capture_output=True, check=True, timeout=600).stdout


def clone(name: str, cache: Path) -> Path:
    target = cache / f"{name}.git"
    if not target.is_dir():
        git(cache, "clone", "--quiet", "--bare", f"https://github.com/apache/{name}", str(target))
    return target


def learn_authors(repository: Path, people: People) -> None:
    """Commit authors are learnt so that their names can be taken out; they are not recorded."""
    log = git(repository, "log", "--all", "--format=%an%x00%ae%x00%cn%x00%ce%x00%B%x01")
    for record in log.decode("utf-8", "replace").split("\x01"):
        parts = record.strip("\n").split("\x00")
        if len(parts) != 5:
            continue
        people.know(name=parts[0], email=parts[1])
        people.know(name=parts[2], email=parts[3])
        for name, address in TRAILER.findall(parts[4]):
            people.know(name=name.strip(), email=address)


def chosen(path: str, prefixes: tuple[str, ...]) -> bool:
    for prefix in prefixes:
        if prefix.endswith("/") and path.startswith(prefix):
            return True
        if prefix.endswith("/*") and path.rpartition("/")[0] == prefix[:-2]:
            return True
        if path == prefix:
            return True
    return False


def files_at(repository: Path, commit: str, prefixes: tuple[str, ...]) -> dict[str, str]:
    """``path -> text`` of the chosen regular files at ``commit``; binary files are left out."""
    found = {}
    for line in git(repository, "ls-tree", "-r", "-z", commit).split(b"\0"):
        if not line:
            continue
        facts, _, path = line.partition(b"\t")
        mode, _, blob = facts.split()
        name = path.decode()
        if mode not in (b"100644", b"100755") or not chosen(name, prefixes):
            continue
        data = git(repository, "cat-file", "blob", blob.decode())
        if b"\0" not in data:
            found[name] = data.decode("utf-8", "replace")
    return found


def removed_file(repository: Path, commit: str, prefixes: tuple[str, ...]) -> tuple[str, str, str]:
    """``(path, last commit that had it, text)`` of the latest removal of a chosen Java file."""
    log = git(
        repository,
        "log",
        "--diff-filter=D",
        "--no-renames",
        "--name-only",
        "--format=%x01%H",
        commit,
    ).decode()
    for entry in log.split("\x01")[1:]:
        deleting, *paths = [line for line in entry.split("\n") if line]
        for path in sorted(paths):
            if path.endswith(".java") and chosen(path, prefixes):
                before = git(repository, "rev-parse", f"{deleting}^").decode().strip()
                return path, before, git(repository, "show", f"{before}:{path}").decode()
    raise ValueError("no removed file in the chosen paths")


def months(first: str, last: str) -> Iterator[str]:
    year, month = map(int, first.split("-"))
    while f"{year}-{month:02d}" <= last:
        yield f"{year}-{month:02d}"
        year, month = (year + 1, 1) if month == 12 else (year, month + 1)


def mail(
    fetcher: Fetcher, domain: str, span: tuple[str, str], subject: str, people: People
) -> Iterator[Message]:
    for month in months(*span):
        query = f"list=issues&domain={domain}&d={month}&header_subject={quote(subject)}"
        for message in corpus_mail.messages(fetcher.get(f"{rules.LISTS}?{query}")):
            corpus_mail.learn(message, people)
            yield message


def threads(fetcher: Fetcher, repo: rules.Repository, people: People) -> list[dict[str, Any]]:
    found: dict[int, dict[str, Any]] = {}
    for message in mail(fetcher, repo.mail_domain, repo.months, repo.name, people):
        corpus_mail.github(message, repo.name, found)
    opened = [
        t
        for _, t in sorted(found.items())
        if t["opened"] and "[bot]" not in t["author"] and not t["title"].startswith("Bump ")
    ]
    return opened[: repo.threads]


def tickets(fetcher: Fetcher, people: People) -> list[corpus_mail.Ticket]:
    found: dict[str, corpus_mail.Ticket] = {}
    subject = f"({rules.JIRA_PROJECT}-"
    for message in mail(fetcher, "maven.apache.org", rules.JIRA_MONTHS, subject, people):
        corpus_mail.jira(message, found)
    wanted = [f"{rules.JIRA_PROJECT}-{n}" for n in rules.JIRA_KEYS]
    return [found[key] for key in wanted if key in found and found[key].created]


def _users(value: Any, people: People) -> None:
    if isinstance(value, dict):
        if value.get("type") in ("known", "unknown") or "userKey" in value:
            people.know(
                name=str(value.get("displayName", "")),
                login=str(value.get("username", "")),
                key=str(value.get("userKey", "")),
            )
        for inner in value.values():
            _users(inner, people)
    elif isinstance(value, list):
        for inner in value:
            _users(inner, people)


def wiki_pages(fetcher: Fetcher, people: People) -> list[dict[str, Any]]:
    found: dict[str, dict[str, Any]] = {}
    expand = "body.storage,ancestors,version,history"
    for search in rules.WIKI_SEARCHES:
        cql = quote(f"space = {rules.SPACE} and type = page and {search}")
        url = f"{rules.CWIKI}/content/search?cql={cql}&expand={expand}&limit=100"
        answer = json.loads(fetcher.get(url))
        if answer.get("_links", {}).get("next"):
            raise ValueError("a search has more pages than one: narrow the rule")
        _users(answer, people)
        for page in answer["results"]:
            found[page["id"]] = page
    return [found[ident] for ident in sorted(found, key=int)]
