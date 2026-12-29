"""The five connector types of the suite, each over its own fake source system with its rig
(``docs/work/M08-8.md`` decision 1). Synthetic data only.

A feed serves the items of ``corpus`` in its source system's own shape. Its rig is entered once;
the process-wide seams the rig replaces are recorded and restored at once, and are in place again
only while the feed is synced (``seams``). ``change`` and ``delete`` edit the source system, never
the platform. ``ref`` names the asset an item becomes.

**Confluence** space permissions and **Jira** security level holders have no source in production
yet (``docs/status.md``, "Waiting for the owner"): the rigs give that evidence through the
connectors' own seams, and so does this suite.
"""

from __future__ import annotations

import contextlib
import io
import os
import shutil
import tempfile
import textwrap
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final
from uuid import UUID

import docx
import pptx
import psycopg
import pytest

from brain.config import Settings
from brain.connectors.files import access_calc
from brain.connectors.github import git_path_policy
from brain.connectors.github.principal_ids_policy import user_principal
from brain.connectors.jira.principal_policy import user_principal as jira_user
from brain.core import connector_api, engine_source
from brain.core.catalog import sources
from brain.testing.fake_git import add_commits
from tests.connectors.confluence import engine_support as wiki_support
from tests.connectors.confluence import model as wiki_model
from tests.connectors.confluence import server as wiki_server
from tests.connectors.files.engine_rig import HOST, files_rig
from tests.connectors.github import org_engine_support, org_fake
from tests.connectors.jira import engine_support as tracker_support
from tests.connectors.jira import model as tracker_model
from tests.connectors.jira import server as tracker_server
from tests.connectors.web.crawl_support import Page, html, status
from tests.connectors.web.static_server import StaticServer
from tests.connectors.web.sync_support import registered_web, web_config
from tests.extraction.docling_inputs import workbook
from tests.extraction.ocr_inputs import document, printed, scan
from tests.extraction.tika_inputs import pdf
from tests.search.sources import corpus
from tests.search.sources.corpus import ITEMS, Item

_JIRA_ANN = jira_user(tracker_server.INSTANCE, "u-ann")
assert _JIRA_ANN is not None
# The principals of the two askers of the user type: the second holds what the first does and,
# of each source type, what lets it see the hidden item.
FIRST_USER: Final = (
    wiki_server.group("staff"),
    tracker_server.group("staff"),
    user_principal("github.com", 8),
    access_calc.other(HOST),
)
SECOND_USER: Final = (
    *FIRST_USER,
    wiki_server.group("devs"),
    # Only she both browses the project and holds the issue's security level.
    _JIRA_ANN.value,
    user_principal("github.com", 7),
    access_calc.uid(HOST, os.getuid()),
)
REPOSITORIES: Final = {corpus.FIRMWARE_REPO: 1001, corpus.SECRET_REPO: 1002}
THREADS: Final = {"float": 1, "label": 2}
ISSUES: Final = {
    "drift": "20001",
    "relay": "20002",
    "supplier": "20003",
    "gauge": "20004",
    "customer": "20005",
}
COMMENT: Final = "30001"
PAGES: Final = {
    "calibration": "1001",
    "escalation": "1002",
    "winter": "1003",
    "enrichment": "1004",
    "lamps": "1005",
    "roster": "1006",
}


class Feed:
    """One source of the world. ``values`` are the settings its connector needs."""

    name: str
    source_id: UUID
    settings: dict[str, Any]

    def __init__(self, name: str) -> None:
        self.name = name
        self.held: list[tuple[object, str, object]] = []
        self.settings = {}

    def keep(self, *targets: tuple[object, str]) -> None:
        self.held = [(target, name, getattr(target, name)) for target, name in targets]

    @contextlib.contextmanager
    def seams(self) -> Iterator[None]:
        with pytest.MonkeyPatch.context() as patch:
            for target, name, value in self.held:
                patch.setattr(target, name, value)
            yield

    def ref(self, key: str) -> str:
        raise NotImplementedError

    async def change(self, key: str, text: str) -> None:
        """Replace the item's last part with ``text`` at the source."""
        raise NotImplementedError

    async def delete(self, key: str) -> None:
        raise NotImplementedError


def _rig_settings(settings: Settings) -> dict[str, Any]:
    return settings.model_dump(exclude_unset=True)


# --- web ------------------------------------------------------------------------------------------


def _page(item: Item, text: str) -> Page:
    return html(title=item.name, body=f"<h1>{item.name}</h1><p>{text}</p>")


class WebFeed(Feed):
    def __init__(self, name: str, server: StaticServer) -> None:
        super().__init__(name)
        self.server = server
        links = [f"/{item.key}" for item in corpus.of(name)]
        server.put("/", html(*links, title="Quillmoor documentation", body="<p>Contents</p>"))
        for item in corpus.of(name):
            server.put(f"/{item.key}", _page(item, item.parts[0]))

    def ref(self, key: str) -> str:
        return f"{self.server.base}/{key}"

    async def change(self, key: str, text: str) -> None:
        self.server.put(f"/{key}", _page(ITEMS[key], text))

    async def delete(self, key: str) -> None:
        self.server.put(f"/{key}", status(410))


@contextlib.asynccontextmanager
async def web_feed(url: str, name: str) -> Any:
    with registered_web(), StaticServer() as server:
        feed = WebFeed(name, server)
        async with await psycopg.AsyncConnection.connect(url, autocommit=True) as conn:
            made = await sources.upsert(
                conn, name=name, connector_type="web", config=web_config(server)
            )
        feed.source_id = made.id
        allow = {
            "sources": [str(made.id)],
            "host": "127.0.0.1",
            "ports": [server.port],
            "networks": ["127.0.0.1/32"],
        }
        feed.settings = {"fetch_allow": [allow]}
        yield feed


# --- the wiki -------------------------------------------------------------------------------------


class WikiFeed(Feed):
    model: wiki_model.Model

    def ref(self, key: str) -> str:
        return PAGES[key]

    async def change(self, key: str, text: str) -> None:
        self.model.bodies[PAGES[key]] = f"<p>{text}</p>"
        self.model.edit(PAGES[key])

    async def delete(self, key: str) -> None:
        self.model.trash(PAGES[key])


def _platform_clock() -> Callable[[], datetime]:
    """The clock of the world's worker, for a connector's reads too, as in production. With the
    rig's own, an hour behind, a second read of the permissions would look older than the first
    and be taken for a kept answer (M12-104)."""
    return lambda: datetime.now(UTC)


def _wiki(stamp: Callable[[], datetime], absent: frozenset[str]) -> wiki_model.Model:
    model = wiki_model.Model(groups=wiki_model.people_groups(), stamp=stamp)
    for item in corpus.of("wiki"):
        if item.key not in absent:
            model.add(PAGES[item.key], "ALPHA", title=item.name)
            model.bodies[PAGES[item.key]] = f"<p>{item.parts[0]}</p>"
    if "roster" not in absent:
        model.restrict(PAGES["roster"], groups=["devs"])
    return model


@contextlib.asynccontextmanager
async def wiki_feed(url: str, root: Path, absent: frozenset[str]) -> Any:
    root.mkdir()
    feed = WikiFeed("wiki")
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(wiki_support, "StepClock", _platform_clock)
        entered = wiki_support.site_rig(url, root, patch, lambda s: _wiki(s, absent))
        rig = await entered.__aenter__()
        feed.keep((engine_source, "fetcher_factory"))
    try:
        feed.source_id, feed.model = rig.source_id, rig.model
        feed.settings = _rig_settings(rig.settings)
        yield feed
    finally:
        await entered.__aexit__(None, None, None)


# --- the issue tracker ----------------------------------------------------------------------------


class TrackerFeed(Feed):
    model: tracker_model.Model

    def ref(self, key: str) -> str:
        return f"comment:{COMMENT}" if key == "moss" else ISSUES[key]

    async def change(self, key: str, text: str) -> None:
        if key == "moss":
            ticket = self.model.issues[ISSUES["drift"]]
            ticket.comments[COMMENT].body = text
            ticket.comments[COMMENT].updated = ticket.updated = self.model.stamp()
        else:
            ticket = self.model.issues[ISSUES[key]]
            ticket.description, ticket.updated = text, self.model.stamp()

    async def delete(self, key: str) -> None:
        self.model.delete(ISSUES[key])


def _tracker(stamp: Callable[[], datetime], absent: frozenset[str]) -> tracker_model.Model:
    model = tracker_model.Model(
        # The developers are staff too: a security level narrows, and its principal must browse.
        members={"staff": ["u-ann", "u-bob"], "devs": ["u-ann"]},
        level_groups=["devs"],
        stamp=stamp,
    )
    model.active = dict.fromkeys(("u-ann", "u-bob"), True)
    model.projects = {
        "10000": tracker_model.Space("ALPHA", ["staff"]),
        "10001": tracker_model.Space("BETA", ["staff"]),
    }
    for number, key in enumerate(ISSUES, start=1):
        if key in absent:
            continue
        item = ITEMS[key]
        level = tracker_model.LEVEL if item.hidden else None
        notes = (COMMENT,) if key == "drift" else ()
        model.add(
            ISSUES[key],
            "10000",
            f"ALPHA-{number}",
            notes,
            item.name,
            description=item.parts[0],
            level=level,
        )
    if "drift" not in absent:
        model.issues[ISSUES["drift"]].comments[COMMENT].body = ITEMS["moss"].parts[0]
    return model


@contextlib.asynccontextmanager
async def tracker_feed(url: str, root: Path, absent: frozenset[str]) -> Any:
    root.mkdir()
    feed = TrackerFeed("tracker")
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(tracker_support, "StepClock", _platform_clock)
        entered = tracker_support.site_rig(url, root, patch, lambda s: _tracker(s, absent))
        rig = await entered.__aenter__()
        feed.keep((engine_source, "fetcher_factory"))
    try:
        feed.source_id, feed.model = rig.source_id, rig.model
        feed.settings = _rig_settings(rig.settings)
        yield feed
    finally:
        await entered.__aexit__(None, None, None)


# --- the Git host ---------------------------------------------------------------------------------


class ForgeFeed(Feed):
    model: org_fake.GitHubModel
    rig: org_engine_support.OrgRig

    def ref(self, key: str) -> str:
        repo = REPOSITORIES[ITEMS[key].extra.get("repo", corpus.FIRMWARE_REPO)]
        if key in THREADS:
            return f"repo/{repo}/issue/{THREADS[key]}"
        return git_path_policy.file_id(repo, ITEMS[key].name.encode())

    async def _commit(self, path: str, content: bytes | None) -> None:
        number = REPOSITORIES[corpus.FIRMWARE_REPO]
        (head,) = await add_commits(self.rig.remotes.paths[number], [{path.encode(): content}])
        self.rig.remotes.push(number, head)
        self.model.touch()

    async def change(self, key: str, text: str) -> None:
        if key in THREADS:
            thread = self.model.repos[REPOSITORIES[corpus.FIRMWARE_REPO]].threads[THREADS[key]]
            thread.body, thread.texts, thread.comments = text, (), 0
            self.model.touch()
        else:
            await self._commit(ITEMS[key].name, text.encode())

    async def delete(self, key: str) -> None:
        await self._commit(ITEMS[key].name, None)


def _forge(absent: frozenset[str]) -> tuple[org_fake.GitHubModel, dict[str, dict[bytes, Any]]]:
    model = org_fake.GitHubModel()
    threads = {
        THREADS[key]: org_fake.Thread(
            "issue",
            ITEMS[key].name,
            comments=len(ITEMS[key].parts) - 1,
            body=ITEMS[key].parts[0],
            texts=ITEMS[key].parts[1:],
        )
        for key in THREADS
        if key not in absent
    }
    model.repos = {
        1001: org_fake.Repo(1001, corpus.FIRMWARE_REPO, collaborators=[8], threads=threads),
        1002: org_fake.Repo(1002, corpus.SECRET_REPO, collaborators=[7]),
    }
    files: dict[str, dict[bytes, Any]] = {corpus.FIRMWARE_REPO: {}, corpus.SECRET_REPO: {}}
    for item in corpus.of("forge"):
        if item.key not in THREADS and item.key not in absent:
            repo = item.extra.get("repo", corpus.FIRMWARE_REPO)
            files[repo][item.name.encode()] = item.parts[0].encode()
    return model, files


@contextlib.asynccontextmanager
async def forge_feed(url: str, root: Path, absent: frozenset[str]) -> Any:
    feed = ForgeFeed("forge")
    model, files = _forge(absent)
    with pytest.MonkeyPatch.context() as patch:
        entered = org_engine_support.org_rig(url, root, patch, model=model, files=files)
        rig = await entered.__aenter__()
        feed.keep((engine_source, "fetcher_factory"), (engine_source, "mirrors_factory"))
    try:
        feed.source_id, feed.model, feed.rig = rig.source_id, model, rig
        feed.settings = _rig_settings(rig.settings) | {"git_mirror_dir": str(root / "mirrors")}
        yield feed
    finally:
        await entered.__aexit__(None, None, None)


# --- the file share -------------------------------------------------------------------------------


def _saved(document: Any) -> bytes:
    out = io.BytesIO()
    document.save(out)
    return out.getvalue()


def _word(item: Item, text: str) -> bytes:
    made = docx.Document()
    made.add_heading(item.parts[0], 1)
    made.add_heading(item.parts[1], 2)
    made.add_paragraph(text)
    return _saved(made)


def _deck(item: Item, text: str) -> bytes:
    made = pptx.Presentation()
    for title, body in ((item.parts[0], item.parts[1]), ("Night mode", text)):
        slide = made.slides.add_slide(made.slide_layouts[1])
        slide.shapes.title.text = title
        slide.placeholders[1].text = body
    return _saved(made)


def _sheet(item: Item, last: str) -> bytes:
    head, row = item.parts[:3], (*item.parts[3:5], last)
    cells: dict[tuple[int, int], object] = {
        (line, column): value
        for line, values in ((1, head), (2, row))
        for column, value in enumerate(values, start=1)
    }
    return workbook([("Spares", cells, False)])


def _file(item: Item, text: str) -> bytes:
    if item.name.endswith(".docx"):
        return _word(item, text)
    if item.name.endswith(".pptx"):
        return _deck(item, text)
    if item.name.endswith(".xlsx"):
        return _sheet(item, text)
    if item.name.endswith("-scan.pdf"):
        picture = printed("\n".join(textwrap.wrap(item.parts[0], 48)), size=(1500, 400))
        return document([scan(picture)])
    if item.name.endswith(".pdf"):
        return pdf([item.parts[0], text])
    heading = item.name.removesuffix(".md").replace("-", " ").title()
    return f"# {heading}\n\n{text}\n".encode()


class ShareFeed(Feed):
    root: Path

    def ref(self, key: str) -> str:
        return ITEMS[key].name

    def write(self, key: str, text: str) -> None:
        item = ITEMS[key]
        path = self.root / item.name
        path.write_bytes(_file(item, text))
        path.chmod(0o600 if item.hidden else 0o644)

    async def change(self, key: str, text: str) -> None:
        self.write(key, text)

    async def delete(self, key: str) -> None:
        (self.root / ITEMS[key].name).unlink()


@contextlib.asynccontextmanager
async def share_feed(url: str, absent: frozenset[str]) -> Any:
    feed = ShareFeed("share")
    # Not under pytest's own directories: they are closed to others, and so would the share be.
    feed.root = Path(tempfile.mkdtemp(prefix="quillmoor-share-"))
    try:
        feed.root.chmod(0o755)
        for item in corpus.of("share"):
            if item.key not in absent:
                feed.write(item.key, item.parts[-1])
        with pytest.MonkeyPatch.context() as patch:
            entered = files_rig(url, feed.root, patch)
            rig = await entered.__aenter__()
            feed.keep((connector_api, "get"))
        try:
            feed.source_id = rig.source_id
            feed.settings = _rig_settings(rig.settings)
            yield feed
        finally:
            await entered.__aexit__(None, None, None)
    finally:
        shutil.rmtree(feed.root, ignore_errors=True)
