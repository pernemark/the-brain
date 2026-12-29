"""The recorded public corpus of ``evaluation/public`` served by the connectors' own fakes.

The titles and texts are the recorded ones. Everything a fake needs beyond them is made up: ids of
organisations, users and projects, dates, commit ids, the web site's index, the hosts
(``example.test``) and, from ``access.toml``, who may see what. Nothing reaches the network.
"""

from __future__ import annotations

import json
import re
import shutil
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from brain.testing.fake_git import Content, add_commits
from tests.connectors.confluence import model as confluence_model
from tests.connectors.github import org_git
from tests.connectors.github.org_fake import ALPHA, BETA, GitHubModel, Repo, Thread
from tests.connectors.jira import model as jira_model
from tests.connectors.web.crawl_support import ROBOTS_OPEN, Page, SiteTransport, html, status

CORPUS = Path(__file__).resolve().parents[2] / "evaluation" / "public"
WEB = "https://docs.example.test"
ORG, ORG_ID = "apache", 500
REPOSITORIES = {ALPHA: "maven-resolver", BETA: "commons-csv"}


def access() -> dict[str, Any]:
    return tomllib.loads((CORPUS / "access.toml").read_text(encoding="utf-8"))


def _records(directory: str) -> list[dict[str, Any]]:
    paths = sorted((CORPUS / directory).glob("*.json"))
    return [json.loads(path.read_text(encoding="utf-8")) for path in paths]


def web() -> SiteTransport:
    files = sorted((CORPUS / "web").rglob("*.html"))
    paths = [f"{p.parent.name}/{p.stem}" for p in files]
    pages = {
        f"{WEB}/robots.txt": ROBOTS_OPEN,
        f"{WEB}/sitemap.xml": status(404),
        f"{WEB}/": html(*(f"/{p}" for p in paths), title="Index of the recorded articles"),
    }
    header = (("Content-Type", "text/html; charset=utf-8"),)
    for path, file in zip(paths, files, strict=True):
        pages[f"{WEB}/{path}"] = Page(200, header, file.read_bytes())
    return SiteTransport([], pages=pages)


def file_share(root: Path) -> None:
    for source in sorted((CORPUS / "files").iterdir()):
        shutil.copyfile(source, root / source.name)
        (root / source.name).chmod(0o644)
    root.chmod(0o755)


def _tree(repository: str, kind: str) -> dict[bytes, Content]:
    top = CORPUS / "github" / repository / kind
    return {
        p.relative_to(top).as_posix().encode(): p.read_bytes()
        for p in sorted(top.rglob("*"))
        if p.is_file()
    }


@dataclass
class Git:
    """The made bare repositories: ``first`` also holds the removed file, ``head`` does not."""

    model: GitHubModel
    remotes: org_git.Remotes
    removed: str
    first: str
    head: str


async def github(root: Path) -> Git:
    model = GitHubModel()
    model.org_ids = {ORG: ORG_ID}
    model.tree = {ORG: {10: None}}
    model.repos = {}
    for ident, name in REPOSITORIES.items():
        repo = Repo(ident, name, owner=ORG, visibility="public", collaborators=[7, 8], teams=[10])
        for thread in _records(f"github/{name}/threads"):
            repo.threads[thread["number"]] = Thread(
                thread["kind"],
                thread["title"],
                comments=len(thread["comments"]),
                body=thread["body"],
                texts=tuple(thread["comments"]),
            )
        model.repos[ident] = repo
    removed = _tree(REPOSITORIES[ALPHA], "removed")
    given = {name: _tree(name, "tree") for name in REPOSITORIES.values()}
    given[REPOSITORIES[ALPHA]] |= removed
    remotes = await org_git.build(model, root, given)
    path = remotes.paths[ALPHA]
    (head,) = await add_commits(path, [dict.fromkeys(removed)])
    org_git.point(path, remotes.heads[ALPHA])
    (name,) = [n.decode() for n in removed]
    return Git(model, remotes, name, remotes.heads[ALPHA], head)


def confluence() -> confluence_model.Model:
    pages = {p["id"]: p for p in _records("confluence")}
    site = confluence_model.Model(
        configured=("MAVEN",),
        spaces=["MAVEN"],
        groups={"staff": ["u-bob"], "leads": ["u-cat"], "devs": ["u-ann"]},
    )
    for ident, page in sorted(pages.items(), key=lambda one: (len(one[1]["ancestors"]), one[0])):
        above = [a for a in page["ancestors"] if a in pages]
        site.add(ident, "MAVEN", holder=above[-1] if above else None, title=page["title"])
        site.bodies[ident] = page["body"]
    for ident in access()["restricted_pages"]:
        site.restrict(ident, groups=["leads"])
    return site


def jira() -> jira_model.Model:
    site = jira_model.Model(
        configured=("MRESOLVER",),
        members={"staff": ["u-bob"], "devs": ["u-ann"]},
        level_groups=["devs"],
        active={"u-ann": True, "u-bob": True},
    )
    site.projects = {"10000": jira_model.Space("MRESOLVER", ["staff"], [], ["devs"])}
    closed = set(access()["restricted_issues"])
    for record in _records("jira"):
        number = int(record["key"].rpartition("-")[2])
        ticket = site.add(
            str(20000 + number),
            "10000",
            record["key"],
            notes=tuple(record["comments"]),
            summary=record["summary"],
            description=record["description"],
            level=jira_model.LEVEL if record["key"] in closed else None,
        )
        for ident, text in record["comments"].items():
            ticket.comments[ident].body = text
    return site


def restricted_titles() -> set[str]:
    """The titles that only ``planner`` may see: the restricted pages and what is under them, and
    the restricted issues' summaries."""
    closed = set(access()["restricted_pages"])
    pages = _records("confluence")
    found = {p["title"] for p in pages if closed & {p["id"], *p["ancestors"]}}
    keys = set(access()["restricted_issues"])
    return found | {r["summary"] for r in _records("jira") if r["key"] in keys}


def closed_part(links: frozenset[str]) -> set[str]:
    """The links of what ``access.toml`` closes to ``intern``, from the records themselves."""
    closed = access()
    pages = [json.loads(p.read_text(encoding="utf-8")) for p in (CORPUS / "confluence").iterdir()]
    ids = set(closed["restricted_pages"])
    ids |= {p["id"] for p in pages if ids & set(p["ancestors"])}
    assert len(ids) > 1
    ends = tuple(f"pageId={ident}" for ident in ids)
    keys = tuple(f"/browse/{key}" for key in closed["restricted_issues"])
    assert closed["restricted_file_share"] is True
    return {
        link
        for link in links
        if link.endswith(ends)
        or link.split("?")[0].endswith(keys)
        or link.startswith("https://files.example.test/")
    }


def slug(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().casefold()
