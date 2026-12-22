"""The synthetic site and the kit scenario of the web connector (M04-5 criterion 4).

Every host is ``site.test`` (RFC 6761) and every page is synthetic. ``KitSite`` serves a mutable
page map over the replay transport and builds the scenario: each ``Step`` edits the map, then the
kit reads a whole pass. The web reports every present page ``added`` on every pass (M04-4
decision 2), so ``expect`` names the deletions (cumulative: a page that still answers 404 is
reported deleted again by the next pass) and the pages a step changes.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace

from brain.connectors.web.connector import WebConnector
from brain.core import connector_api
from brain.testing.connector_contract import Scenario, Step

from .crawl_support import HTML, SITE, Page, Web, html, redirect, status, web

PUBLIC = frozenset({"public"})
MAX_ITEM_BYTES = 40000
NAMES = ("a", "nul", "sur", "long", "g404", "g410", "locked", "moved", "noidx", "flaky")


def ident(path: str) -> str:
    return f"{SITE}{path}"


def page(name: str, version: int = 1, *links: str, title: str | None = None) -> Page:
    return html(*links, title=title or f"Page {name}", body=f"<p>{name} version {version}</p>")


def raw_title(raw: bytes) -> Page:
    """A page whose title bytes are given as they are (NUL, a lone surrogate in UTF-8 form)."""
    body = b"<html><head><title>" + raw + b"</title></head><body><p>raw title</p></body></html>"
    return Page(200, (("Content-Type", HTML),), body)


def home(*paths: str) -> Page:
    return html(*paths, title="Home", body="<p>home</p>")


@dataclass
class KitSite:
    """The site, its source and the scenario over them."""

    w: Web = field(init=False)
    linked: list[str] = field(default_factory=lambda: [f"/{name}" for name in NAMES])

    def __post_init__(self) -> None:
        pages = {ident("/"): home(*self.linked)}
        pages[ident("/a")] = page("a")
        pages[ident("/nul")] = raw_title(b"has a \x00 nul")
        pages[ident("/sur")] = raw_title("lone \ud800 surrogate".encode("utf-8", "surrogatepass"))
        pages[ident("/long")] = page(
            "long", title="long title " + "x" * (connector_api.MAX_TITLE_BYTES + 50)
        )
        for name in ("g404", "g410", "locked", "moved", "noidx", "flaky"):
            pages[ident(f"/{name}")] = page(name)
        self.w = web(pages, {}, max_item_bytes=MAX_ITEM_BYTES)

    @property
    def pages(self) -> dict[str, Page]:
        return self.w.transport.pages

    def put(self, path: str, new: Page) -> None:
        self.pages[ident(path)] = new

    def link(self, *paths: str) -> None:
        self.linked.extend(paths)
        self.put("/", home(*self.linked))

    def make(self) -> WebConnector:
        return self.w.connector()


def scenario(
    site: KitSite, *, snapshot: bool = True, denied: bool = False, duplicates: bool = False
) -> Scenario:
    """Adds, a changed body, 404 and 410, a redirect in scope, ``noindex``, a page over
    ``max_item_bytes``, a 503 and its recovery, and a last step that leaves a page deleted.

    Both options are off by default and used only by ``test_contract_kit_open_points.py``:
    ``denied`` adds a page that answers 403 and later 200 again (its ``fetch`` raises
    ``ItemDenied``, which the kit accepts for a deleted item only after M04-17) and ``duplicates``
    adds a duplicate pair, a documented limit of the kit."""
    ids = {name: ident(f"/{name}") for name in (*NAMES, "moved-to", "d1", "d2", "big")}
    a, big, flaky = ids["a"], ids["big"], ids["flaky"]

    def gone(*names: str) -> dict[str, str]:
        return {ids[name]: "deleted" for name in names}

    # A page that still answers 404 or 410 is reported deleted again by every later pass, and the
    # kit wants each of them expected: ``deleted`` grows with the steps.
    deleted: list[str] = []

    def and_gone(*names: str) -> dict[str, str]:
        deleted.extend(name for name in names if name not in deleted)
        return gone(*deleted)

    def put_gone(*names: str) -> None:
        for name in names:
            site.put(f"/{name}", status(404 if name != "g410" else 410))

    def moved_in_scope() -> None:
        site.put("/moved", redirect("/moved-to"))
        site.put("/moved-to", page("moved-to"))
        site.link("/moved-to")

    def noindex() -> None:
        site.put("/noidx", html(title="Page noidx", head='<meta name="robots" content="noindex">'))
        if duplicates:
            shared = page("shared")
            site.put("/d1", shared)
            site.put("/d2", shared)
            site.link("/d1", "/d2")

    def too_big() -> None:
        site.put("/big", html(title="Big", body="<p>" + "z" * (MAX_ITEM_BYTES + 10) + "</p>"))
        site.link("/big")

    oversized = frozenset({big})
    steps = [
        Step(
            "first pass",
            lambda: None,
            expect={ids[name]: "added" for name in ("a", "nul", "sur", "long")},
            principals={a: PUBLIC},
        ),
        Step(
            "a changed body",
            lambda: site.put("/a", page("a", 2)),
            expect={a: "added"},
            principals={a: PUBLIC},
        ),
        Step(
            "404 and 410",
            lambda: put_gone("g404", "g410"),
            expect=and_gone("g404", "g410"),
        ),
    ]
    if denied:
        steps += [
            Step(
                "403",
                lambda: site.put("/locked", status(403)),
                expect=and_gone("locked"),
                denied=frozenset({ids["locked"]}),
            ),
            Step(
                "200 again after 403",
                lambda: site.put("/locked", page("locked", 2)),
                expect={ids["locked"]: "added"} | gone(*(n for n in deleted if n != "locked")),
                principals={ids["locked"]: PUBLIC},
            ),
        ]
        deleted.remove("locked")
    steps += [
        Step(
            "a redirect within scope",
            moved_in_scope,
            expect={ids["moved-to"]: "added"} | and_gone("moved"),
        ),
        Step(
            "noindex" + (" and a duplicate pair" if duplicates else ""),
            noindex,
            expect=and_gone("noidx", *(("d2",) if duplicates else ())),
        ),
        Step(
            "a page over max_item_bytes",
            too_big,
            expect={big: "added"} | and_gone(),
            too_large=oversized,
        ),
        Step(
            "one page answers 503",
            lambda: site.put("/flaky", status(503)),
            expect=and_gone(),
            unknown=frozenset({flaky}),
            too_large=oversized,
        ),
        Step(
            "the page answers 200 again",
            lambda: site.put("/flaky", page("flaky")),
            expect={flaky: "added"} | and_gone(),
            principals={flaky: PUBLIC},
            too_large=oversized,
        ),
        Step(
            "left deleted",
            lambda: site.put("/a", status(404)),
            expect=and_gone("a"),
            too_large=oversized,
        ),
    ]
    seed = ["/", *(f"/{name}" for name in NAMES)]
    return Scenario(site.w.source, with_public_evidence(steps, seed), snapshot=snapshot)


def with_public_evidence(steps: list[Step], first_pages: list[str]) -> list[Step]:
    """Every step states ``public`` for each page then live: the first pages and every ``added``
    one, less those deleted and those the step lists as unknown, denied or too large (their
    evidence is not stated: the connector reads no page over the bound)."""
    live = {ident(path) for path in first_pages}
    stated = []
    for step in steps:
        for key, kind in step.expect.items():
            if kind == "deleted":
                live.discard(key)
            else:
                live.add(key)
        principals = dict.fromkeys(live - step.unknown - step.denied - step.too_large, PUBLIC)
        stated.append(replace(step, principals=principals))
    return stated
