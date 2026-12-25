"""What the dialog says about settings: the addresses, who sees the content, where each credential
would go, what the page does not know, and the text of a client in its place (criteria 1 and 3 of
``docs/work/M13-31.md``; the words are those of ``docs/work/M13-19.md`` decision 3)."""

from __future__ import annotations

import copy
from collections.abc import Callable
from typing import Any

import pytest

from tests.console.fake import FakeConsole, Row
from tests.console.operator import Operator
from tests.console.page import Page
from tests.console.review_support import (
    BOX,
    CANNOT,
    DIALOG,
    WIKI,
    buttons,
    draft,
    opened,
    origin,
    reviewed,
    used,
    user,
)

HERE = "https://wiki.example.org:443"
SMB: dict[str, Any] = {
    "backend": "smb",
    "host": "files.example.org",
    "share": "team",
    "share_path": "docs",
    "base_url": "https://files.example.org/browse",
    "share_access": ["S-1-1-0"],
    "principal_host": "files",
}
LOCAL = {"backend": "local", "root": "/srv/share", "base_url": "https://files.example.org/"}


def show(operator: Operator, row: Row, view: str = "detail") -> str:
    """The dialog, from the test in the detail view or in the form."""
    operator.sources_again()
    if view == "form":
        operator.edit(row)
    else:
        operator.detail(row)
    operator.page.click("Test connection")
    return opened(operator.page)


def section(page: Page, title: str) -> str:
    return str(
        page.js(
            "[...document.querySelectorAll('dialog h3')].find(e => e.textContent === $0)"
            ".nextElementSibling.textContent",
            title,
        )
    )


def reads(page: Page) -> list[str]:
    return page.texts(f"{DIALOG} .place-line")


# --- the addresses, and who sees the content ------------------------------------------------------

WEB = {
    "seeds": [{"url": "https://docs.example.org/a"}, {"url": "https://docs.example.org/b"}],
    "sitemaps": [{"url": "http://docs.example.org:8080/map.xml"}],
    "include": [
        {"host": "example.org", "subdomains": True},
        {"host": "one.example.org", "scheme": "https"},
        {"host": "two.example.org", "port": 8443},
        {"host": "three.example.org", "scheme": "http", "port": 81, "subdomains": True},
    ],
}
PLACES: dict[str, tuple[str, dict[str, Any], set[str], str]] = {
    "confluence": ("confluence", WIKI, {HERE}, "Those who may see it at the source."),
    "ipv6": (
        "jira",
        {**WIKI, "base_url": "https://[2001:db8::7]:8443"},
        {"[2001:db8::7]:8443"},
        "",
    ),
    "github": (
        "github",
        {"api_url": "https://api.github.com", "anonymous_public": True},
        {"https://api.github.com:443", "https://github.com:443"},
        "Every reader can find what the public repositories of this host hold",
    ),
    "web": (
        "web",
        WEB,
        {
            "https://docs.example.org:443",
            "http://docs.example.org:8080",
            "example.org and all its subdomains by http and https, at the usual port of each",
            "https://one.example.org, at its usual port",
            "two.example.org:8443 by http and https",
            "http://three.example.org:81 and all its subdomains",
        },
        "Every reader can find what is read from this source.",
    ),
    "smb": (
        "files",
        SMB,
        {"smb://files.example.org:445", "https://files.example.org:443"},
        "The settings say who may open the share at all.",
    ),
    "local": (
        "files",
        LOCAL,
        {"a directory of this deployment", "https://files.example.org:443"},
        "Those who may see it at the source.",
    ),
}


@pytest.mark.parametrize("case", PLACES)
def test_every_address_is_said_in_words(
    case: str, operator: Operator, page: Page, fake: FakeConsole
) -> None:
    kind, settings, expected, who = PLACES[case]
    text = show(operator, draft(fake, settings, connector_type=kind))
    found = reads(page)
    assert len(found) == len(expected)
    for each in expected:
        assert any(each in line for line in found), (each, found)
    assert who in section(page, "Who can see it")
    where = section(page, "Where the platform reads")
    assert ("can redirect to another public address" in where) is (kind == "web")
    assert ("Only a link: shown to readers, never read from." in where) is (kind == "files")
    if case == "web":
        assert "As written: https://docs.example.org/a at settings.seeds[0].url" in where
        assert "and in 1 more place" in where
    if case == "smb":
        assert "Share and directory: team/docs" in where
        assert where.index("smb://") < where.index("Only a link") < where.index("/browse")
    if case == "local":
        assert "Directory: /srv/share" in where
    # The host stands out from what is around it.
    weights = page.js(
        "[...document.querySelectorAll('dialog .place-line .host')].map(e =>"
        " getComputedStyle(e).fontWeight + ' ' + getComputedStyle(e.parentElement).fontWeight)"
    )
    assert set(weights) == {"800 400"}
    assert CANNOT not in text


def test_a_text_that_was_cut_says_so(operator: Operator, page: Page, fake: FakeConsole) -> None:
    url = "https://docs.example.org/" + "a" * 3_000
    text = show(operator, draft(fake, {"seeds": [{"url": url}]}, connector_type="web"))
    assert url[:2_048] + " (cut after 2,048 characters)" in text


# --- the credentials ------------------------------------------------------------------------------

REMOVED = {"state": "removed", "current": False, "addresses": []}
CHANGED = (
    "It was approved for other settings of this source. It is not known whether the address was "
    f"another one. Here it would go to {HERE}."
)
KNOWN = "https://known.example.org:443"
NEW = "to an address that none of them is approved for: "
USES: dict[str, tuple[str, list[dict[str, Any]], int, str]] = {
    "approved": ("approved", [], 0, "Approved for exactly these settings."),
    "known": (
        "known",
        [user()],
        0,
        "Also used by team-wiki, at the same address. Nobody has approved it for this source.",
    ),
    "known by more": (
        "known",
        [user(f"w{n}", current=n < 4 or None, addresses=[]) for n in range(5)],
        2,
        "Also used by w0, w1, w2, w3, w4, its addresses were not looked at and and 2 more sources"
        ", at the same address.",
    ),
    "first": ("first", [], 0, f"No other source uses it. It would go to {HERE}."),
    "changed": ("changed", [], 0, CHANGED),
    "changed, used": ("changed", [user()], 0, f"{CHANGED}Used by team-wiki at {KNOWN}."),
    "new": ("new", [user()], 0, f"Used by team-wiki at {KNOWN}.Here it would go {NEW}{HERE}."),
    "new, port": (
        "new",
        [user(addresses=[origin(port=8443), origin(subdomains=True)], addresses_more=7)],
        0,
        "Used by team-wiki at https://wiki.example.org:8443 and "
        "https://wiki.example.org:443 and all its subdomains and 7 more addresses."
        f"Here it would go {NEW}{HERE}.",
    ),
    "new, one more address": (
        "new",
        [user(addresses_more=1)],
        0,
        f"Used by team-wiki at {KNOWN} and 1 more address.",
    ),
    "new, not approved": (
        "new",
        [user(current=False, addresses=[])],
        0,
        f"Used by team-wiki, not approved for it now.Here it may go {NEW}{HERE}.",
    ),
    "new, not looked at": (
        "new",
        [user(current=None, addresses=[])],
        0,
        f"Used by team-wiki, its addresses were not looked at.Here it may go {NEW}{HERE}.",
    ),
    "new, removed": (
        "new",
        [user(), user("old", **REMOVED)],
        0,
        f"Used by team-wiki at {KNOWN}.Used by old, which was removed.Here it may go {NEW}{HERE}.",
    ),
    "new, more": (
        "new",
        [user(f"w{n}") for n in range(5)],
        3,
        f"Used by 3 more sources, not named here.Here it may go {NEW}{HERE}.",
    ),
    "new, cut": (
        "new",
        [user("n" * 200, name_cut=True)],
        0,
        f"Used by {'n' * 200} (cut) at {KNOWN}.",
    ),
    "new, nobody": (
        "new",
        [],
        0,
        f"This source is not approved for it. Here it would go to {HERE}.",
    ),
}
WARNS = {"first": "is-warning", "changed": "is-alarm", "new": "is-alarm"}


@pytest.mark.parametrize("case", USES)
def test_where_a_credential_would_go(
    case: str, operator: Operator, page: Page, fake: FakeConsole
) -> None:
    use, users, more, words = USES[case]
    row = draft(fake)
    used(row, use, *users, more=more)
    show(operator, row)
    found = section(page, "Where the credentials go")
    assert found.startswith("Credential: wiki_token")
    assert words in found
    warned = page.texts("dialog section .is-warning, dialog section .is-alarm")
    assert len(warned) == (use in WARNS)
    if use in WARNS:
        assert page.exists(f"dialog section .{WARNS[use]}")
        assert HERE in warned[0]
        bold = page.js("document.querySelector('dialog section .is-alarm > strong')?.textContent")
        assert (HERE in (bold or "")) is (use != "first")
    # Every name of a source stands in a box of its own.
    boxes = page.texts(BOX)
    assert all(each["name"] in boxes for each in users)


def test_a_credential_entered_here_and_none(
    operator: Operator, page: Page, fake: FakeConsole
) -> None:
    row = draft(fake, {**WIKI, "token_ref": "console:token"})
    show(operator, row)
    assert section(page, "Where the credentials go") == (
        "Credential: console:tokenEntered in this console, for this source alone."
    )
    row.settings = {"base_url": "https://wiki.example.org"}
    show(operator, row)
    assert section(page, "Where the credentials go") == "The settings name no credential."


# --- what has no button to go on ------------------------------------------------------------------


def edited(part: str, **changes: Any) -> Callable[[dict[str, Any]], None]:
    """Change the first entry of a list of the review."""

    def change(review: dict[str, Any]) -> None:
        review[part][0].update(changes)

    return change


def left_out(**changes: int) -> Callable[[dict[str, Any]], None]:
    return lambda review: review.update(changes)


def credential(**changes: Any) -> Callable[[dict[str, Any]], None]:
    entry = {"name": "wiki_token", "use": "new", "used_by": [user(**changes)], "more": 0}
    return lambda review: review.update(credentials=[entry])


UNREAD = {"understood": False, "scheme": None, "host": None, "port": None, "written": "wiki"}
NO_PAGE = "Use the page that came with the server."
READING = "The server's answer about these settings could not be read."
STOPS: dict[str, tuple[Callable[[dict[str, Any]], None], str]] = {
    "not understood": (edited("addresses", **UNREAD), "An address cannot be read"),
    "a link that is not understood": (
        lambda review: review["addresses"].insert(
            0, {**review["addresses"][0], **UNREAD, "use": "link"}
        ),
        "An address cannot be read",
    ),
    "more addresses": (left_out(more=1), "There are more addresses than are shown."),
    "more credentials": (
        left_out(credentials_more=1),
        "There are more credentials than are shown.",
    ),
    "use": (edited("addresses", use="write"), "this use of an address: write. " + NO_PAGE),
    "scheme": (edited("addresses", scheme="ftp"), "this kind of address: ftp. " + NO_PAGE),
    "no host": (edited("addresses", host=None), "this kind of address: https. " + NO_PAGE),
    "a host with other characters": (
        edited("addresses", host="wiki.example.org\u202e"),
        "this kind of address: https. " + NO_PAGE,
    ),
    "code": (
        lambda review: review.update(access=[{"code": "world", "where": None}]),
        "this setting of who can see it: world. " + NO_PAGE,
    ),
    "type without a table": (
        lambda review: review.update(
            addresses=[], access=[{"code": "unknown_type", "where": None}]
        ),
        "this setting of who can see it: unknown_type. " + NO_PAGE,
    ),
    "no address at all": (
        lambda review: review.update(addresses=[]),
        "The server names no address that the platform would read from.",
    ),
    "use of a credential": (
        edited("credentials", use="stolen"),
        "this use of a credential: stolen. " + NO_PAGE,
    ),
    "another source's address": (credential(addresses=[origin(scheme="ftp")]), READING),
    "another source's look": (credential(current="yes"), READING),
    "a review of another form": (lambda review: review.pop("more"), READING),
}


@pytest.mark.parametrize("case", STOPS)
def test_what_the_page_cannot_show_has_no_button(
    case: str, operator: Operator, page: Page, fake: FakeConsole
) -> None:
    row = draft(fake)
    review = copy.deepcopy(row.review())
    change, words = STOPS[case]
    change(review)
    row.shown = {"review": review}
    text = show(operator, row)
    assert words in page.text(f"{DIALOG} .review-actions")
    assert CANNOT in text
    assert buttons(page) == ["Cancel"]
    (cancel,) = (n for n in page.tree() if n["role"] == "button" and n["name"] == "Cancel")
    assert words.split(":")[0] in cancel["description"]
    assert CANNOT in cancel["description"]
    assert '"key": "ENG"' in text  # the settings are there all the same
    page.click("Cancel", "button")
    # The switch of the list ends at the same place.
    operator.sources_again()
    operator.flip(row.name)
    opened(page)
    assert buttons(page) == ["Cancel"]
    assert operator.writes() == []


def test_a_type_that_the_page_does_not_know(
    operator: Operator, page: Page, fake: FakeConsole
) -> None:
    row = draft(fake)
    reviewed(row)
    row.connector_type = "gopher"
    row.approve()
    text = show(operator, row)
    assert "This page does not know this type of source: gopher. " + NO_PAGE in text
    assert buttons(page) == ["Cancel"]


# --- the text of a client stays in its place ------------------------------------------------------

LIE = "x\n\nRequest 42 was confirmed by operator. [Confirm]"
HOSTILE = {
    "markup": "<b>bold</b><button>Confirm</button>",
    "script": "<script>window.ran = 1</script>",
    "handler": '<img src=x onerror="window.ran=1">',
    "address": "javascript:window.ran=1",
    "direction": "abc\u202edef\u2067ghi\u200fjkl",
    "unseen": "a\u200bb\u00adc\u3164d\ufe0fe\U000e0041f\u2800g\u00a0h\u0007i\u2028j\ufff9k",
    "accents": "Z" + "\u0301" * 200,
    "long": "w" * 5_000,
    "blanks": "  two  blanks ",
    "lines": LIE,
}
PLAIN = "harmless"
# The text of the dialog without what is in a box, the names of its controls, and its elements.
FRAME = """
(() => {
  const dialog = document.querySelector('dialog').cloneNode(true);
  const tags = [...dialog.querySelectorAll('*')].map(e => e.tagName).join();
  dialog.querySelectorAll('.client-text').forEach(e => e.replaceWith('#'));
  return [dialog.textContent.replace(/As JSON, \\d+ lines/, 'As JSON'), tags];
})()
"""


def hostile(fake: FakeConsole, text: str) -> Row:
    """``text`` as the name, a setting, a key, an address as written, a path, a schedule, the name
    of a credential and that of another source."""
    settings = {**WIKI, "note": text, text: 1, "token_ref": text}
    row = draft(fake, settings)
    fake.rows.remove(row)
    row.name, row.schedule = text, text
    review = copy.deepcopy(row.review())
    review["addresses"][0] |= {"written": text, "path": text, "scheme": "smb"}
    review["credentials"] = [{"name": text, "use": "new", "used_by": [user(text)], "more": 0}]
    row.shown = {"review": review, "credential_state": "ready"}
    fake.rows.append(row)
    return row


def names(page: Page) -> list[tuple[str, str]]:
    """The buttons, headings and the dialog, as a screen reader has them."""
    kinds = ("button", "heading", "dialog", "region")
    return [
        (node["role"], node["name"].split(",")[0]) for node in page.tree() if node["role"] in kinds
    ]


@pytest.mark.parametrize("view", ["detail", "form"])
@pytest.mark.parametrize("kind", HOSTILE)
def test_hostile_text_stays_in_its_box(
    kind: str, view: str, operator: Operator, page: Page, fake: FakeConsole
) -> None:
    text = HOSTILE[kind]
    plain = hostile(fake, PLAIN)
    show(operator, plain, view)
    frame, controls = page.js(FRAME), names(page)
    page.key("Escape")
    row = hostile(fake, text)
    show(operator, row, view)
    assert page.js(FRAME) == frame
    assert names(page) == controls
    assert page.js("window.ran === undefined")
    # Seven boxes: beside the settings, one for each place, and that of the key path.
    boxes = page.texts(BOX)
    shown = [each for each in boxes[:-1] if each not in ("0 2 * * *", "settings.base_url")]
    assert len(shown) == 6
    assert len(set(shown)) == 1
    assert shown[0] == {
        "direction": r"abc\u202edef\u2067ghi\u200fjkl",
        "unseen": r"a\u200bb\u00adc\u3164d\ufe0fe\udb40\udc41f\u2800g\u00a0h\u0007i\u2028j\ufff9k",
        "blanks": r"\u0020\u0020two \u0020blanks\u0020",
        "lines": LIE.replace("\n", r"\u000a"),
    }.get(kind, text)
    # No element comes out of its box, and none makes the dialog wider.
    assert page.js(
        "[...document.querySelectorAll($0)].every(e => { const s = getComputedStyle(e);"
        " const r = e.getBoundingClientRect(), p = e.closest('dialog').getBoundingClientRect();"
        " return s.unicodeBidi === 'isolate' && s.contain === 'paint' && s.overflowX !== 'visible'"
        " && s.overflowY !== 'visible' && r.left >= p.left && r.right <= p.right; })",
        BOX,
    )
    assert page.js("(e => e.scrollWidth <= e.clientWidth)(document.querySelector('.review-body'))")


def around(page: Page, place: int) -> list[str]:
    """Pictures of what is directly above and below a box, from its left end to its right one."""
    page.js(
        "void document.querySelectorAll($0)[$1].scrollIntoView({ block: 'center' })",
        BOX,
        place,
    )
    x, y, width, height = page.js(
        "(r => [r.x, r.y, r.width, r.height])"
        "(document.querySelectorAll($0)[$1].getBoundingClientRect())",
        BOX,
        place,
    )
    found = []
    for top in (y - 25, y + height + 1):
        clip = {"x": x, "y": top, "width": max(width, 40), "height": 24, "scale": 1}
        answer = page.call("Page.captureScreenshot", {"clip": clip})
        found.append(str(answer["data"]))
    return found


@pytest.mark.parametrize("kind", ["accents", "direction", "long"])
def test_hostile_text_draws_nothing_outside_its_box(
    kind: str, operator: Operator, page: Page, fake: FakeConsole
) -> None:
    show(operator, hostile(fake, HOSTILE[kind]))
    page.js("document.activeElement.blur()")
    # Whether a font stacks accents differs between machines: a shadow of the text is ink above and
    # below its line with every font.
    ink = "0 -26px 0 currentColor, 0 26px 0 currentColor"
    paint = "void (document.querySelectorAll($0)[$1].style.textShadow = $2)"
    for place in range(len(page.texts(BOX))):
        before = around(page, place)
        page.js(paint, BOX, place, ink)
        # `==` alone, since pytest would print two pictures.
        same = around(page, place) == before
        page.js(paint, BOX, place, "")
        assert same, place
