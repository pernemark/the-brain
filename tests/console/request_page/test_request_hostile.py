"""Text that a client wrote stays in its place, in the list and in the view of one request
(criterion 6)."""

from __future__ import annotations

import copy

import pytest

from tests.console.fake_requests import ENABLE, RequestConsole, result
from tests.console.page import Page
from tests.console.request_page.reader import Reader
from tests.console.review_support import WIKI, draft, user
from tests.console.test_review_words import HOSTILE, LIE, PLAIN

BOX = ".content .client-text"
ESCAPED = {
    "direction": r"abc\u202edef\u2067ghi\u200fjkl",
    "unseen": r"a\u200bb\u00adc\u3164d\ufe0fe\udb40\udc41f\u2800g\u00a0h\u0007i\u2028j\ufff9k",
    "blanks": r"\u0020\u0020two \u0020blanks\u0020",
    "lines": LIE.replace("\n", r"\u000a"),
}
# The view without what is in a box: its text, its elements and what they hold.
FRAME = """
(() => {
  const view = document.querySelector('#main').cloneNode(true);
  view.querySelectorAll('.client-text')
    .forEach(e => e.replaceWith(e.localName === 'pre' ? '#J' : '#'));
  const all = [...view.querySelectorAll('*')].map(e => e.tagName + [...e.attributes]
    .filter(a => !['id', 'aria-describedby', 'style'].includes(a.name))
    .map(a => a.name + '=' + a.value).join());
  return [document.title, location.hash, document.querySelector('#band').textContent,
    view.textContent.replace(/As JSON, \\d+ lines/, 'As JSON').replaceAll(' (5000 characters)', '')
      .replaceAll(' (cut)', ''), all];
})()
"""
INSIDE = """
[...document.querySelectorAll($0)].every(e => { const s = getComputedStyle(e);
  const r = e.getBoundingClientRect(), p = e.closest('.card').getBoundingClientRect();
  return s.unicodeBidi === 'isolate' && s.contain === 'paint' && s.whiteSpaceCollapse === 'preserve'
    && s.overflowX !== 'visible'
    && s.overflowY !== 'visible' && s.fontFamily.includes('mono') && s.borderStyle === 'solid'
    && r.left >= p.left && r.right <= p.right && r.top >= p.top && r.bottom <= p.bottom; })
"""


def ask_hostile(fake: RequestConsole, text: str, ended: bool = False) -> None:
    """Request 42 with ``text`` at every place where a client can write one."""
    fake.asked.clear()
    fake.rows = [row for row in fake.rows if row.name == "issue-tracker"]
    settings = {**WIKI, "note": text, text: 1, "token_ref": text}
    row = draft(fake, settings)
    row.id = "0b8f7c52-2f8e-4b0e-9a3d-5f1f7f0a1c42"
    row.name = row.schedule = row.reconcile_schedule = text
    review = copy.deepcopy(row.review())
    review["addresses"][0] |= {"written": text, "path": text, "scheme": "smb"}
    review["credentials"] = [{"name": text, "use": "new", "used_by": [user(text)], "more": 0}]
    row.shown = {"review": review, "credential_state": "ready"}
    steps = [{"action": "credentials", "fields": [text]},
             {"action": "approve", "references": [text]}, ENABLE]  # fmt: skip
    fake.outside = True  # nothing of this is a value of the contract
    asked = fake.ask(text, steps=steps)
    if ended:
        asked.moved("failed", failed_code=text)
        asked.result = result(*((a, "failed", text) for a in ("credentials", "approve", "enable")))


def show(reader: Reader, view: str) -> None:
    if view == "list":
        reader.requests_list("All")
    else:
        reader.request(42)


def names(page: Page) -> list[tuple[str, str]]:
    """Everything that a screen reader names and that can be used, and the headings."""
    kinds = ("button", "heading", "link", "region", "radio", "status", "alert")
    return [
        (node["role"], node["name"].split(",")[0])
        for node in page.tree()
        if node["role"] in kinds and "client-text" not in node["name"]
    ]


def check_box(kind: str, view: str, reader: Reader, page: Page, fake: RequestConsole) -> None:
    text = HOSTILE[kind]
    ask_hostile(fake, PLAIN, view == "ended")
    show(reader, view)
    frame, controls = page.js(FRAME), names(page)
    assert frame[0] == ("Requests" if view == "list" else "Request 42") + " · The Brain"
    ask_hostile(fake, text, view == "ended")
    show(reader, view)
    found = page.js(FRAME)
    for part, same in zip(found, frame, strict=True):
        assert part == same
    assert names(page) == controls
    assert page.js("window.ran === undefined")
    whole = ESCAPED.get(kind, text)
    boxes = [each for each in page.texts(BOX) if each != "settings.base_url"]
    if view == "request":
        settings = boxes.pop()
        assert "\u202e" not in settings
        assert "\u0007" not in settings
    expected = {"list": 1, "request": 10, "ended": 11}[view]
    assert len(boxes) == expected
    assert set(boxes) == {whole[:80] if view == "list" else whole}
    assert ("(cut)" in page.text(".content")) is (view == "list" and len(text) > 80)
    # A long one scrolls in its box, so its length stands behind it.
    counted = page.text(".content").count("(5000 characters)")
    assert counted == {"request": 4, "ended": 3}.get(view, 0) * (kind == "long")
    for width in (1280, 360):
        page.size(width, 900)
        assert page.js(INSIDE, BOX), width
        assert page.js("(e => e.scrollWidth === e.clientWidth)(document.documentElement)"), width


@pytest.mark.parametrize("kind", HOSTILE)
def test_hostile_text_stays_in_its_box(
    kind: str, reader: Reader, page: Page, fake: RequestConsole
) -> None:
    for view in ("list", "request", "ended"):
        fake.begin((kind, view))
        check_box(kind, view, reader, page, fake)


def around(page: Page, place: int) -> list[str]:
    """Pictures of what is around a box: above and below it over the width of its card, and beside
    it."""
    page.js(
        "void document.querySelectorAll($0)[$1].scrollIntoView({ block: 'center' })", BOX, place
    )
    x, y, width, height, left, right = page.js(
        "(e => { const r = e.getBoundingClientRect(), p = e.closest('.card')"
        ".getBoundingClientRect(); return [r.x, r.y, r.width, r.height, p.x, p.right]; })"
        "(document.querySelectorAll($0)[$1])",
        BOX,
        place,
    )
    found = []
    for clip in (
        (left, y - 25, right - left, 24),
        (left, y + height + 1, right - left, 24),
        (left, y, x - left - 1, height),
        (x + width + 1, y, right - x - width - 1, height),
    ):
        if min(clip[2:]) < 1:
            continue
        keys = dict(zip(("x", "y", "width", "height"), clip, strict=True))
        answer = page.call("Page.captureScreenshot", {"clip": {**keys, "scale": 1}})
        found.append(str(answer["data"]))
    return found


@pytest.mark.parametrize("view", ["list", "request"])
def test_hostile_text_draws_nothing_outside_its_box(
    view: str, reader: Reader, page: Page, fake: RequestConsole
) -> None:
    ask_hostile(fake, HOSTILE["accents"])
    show(reader, view)
    page.js("document.activeElement.blur()")
    # Whether a font stacks accents differs between machines: a shadow of the text is ink around it
    # with every font.
    ink = ", ".join(f"{at} 0 currentColor" for at in ("0 -26px", "0 26px", "-40px 0", "40px 0"))
    paint = "void (document.querySelectorAll($0)[$1].style.textShadow = $2)"
    for place in range(len(page.texts(BOX))):
        before = around(page, place)
        page.js(paint, BOX, place, ink)
        same = around(page, place) == before  # `==` alone, since pytest would print the pictures
        page.js(paint, BOX, place, "")
        assert same, place


NAME = ".content > section:first-child > .facts .client-text"
# Texts that look the same without a mark.
ALIKE = [
    "HR docs", "HR  docs", "HR docs ", " HR docs", "HR\u00a0docs", "HR\u2003docs", "HR\ndocs",
    "HR\r\ndocs", "HR\tdocs", "HR\u200b docs", "HR docs\u3164", "HR docs\u2800", "HR docs\ufe0f",
    "HR docs\u00ad", "HR docs\U000e0041", "\u202dHR docs", "HR docs\u2028", "HR docs\u0000",
    r"HR docs\u2800", r"HR\u000adocs", r"HR docs\u0020", r"HR docs\u005cu2800",
]  # fmt: skip


def test_no_two_texts_look_the_same(reader: Reader, page: Page, fake: RequestConsole) -> None:
    """By what is painted: the text as it is laid out, without what shows nothing."""
    row = fake.row("team-share")
    fake.ask("team-share", steps=[ENABLE])
    looks = set()
    for name in ALIKE:
        row.name = name
        reader.requests_list()
        looks.add(page.js("document.querySelector($0).innerText", BOX))
        reader.request(42)
        looks.add(page.js("document.querySelector($0).innerText", NAME))
    assert len(looks) == len(ALIKE)
    printable = set("HRdocsu0123456789abef \\")
    assert set("".join(looks)) <= printable
    assert not any("  " in each or each != each.strip() for each in looks)


def test_the_name_of_an_identity(reader: Reader, page: Page, fake: RequestConsole) -> None:
    """It stands in a sentence only while it has the form of such a name."""
    fake.outside = True
    for name, plain in (
        ("operator-mcp", True), ("a", True), ("a" * 32, True), ("a" * 33, False), ("", False),
        ("operator. Confirmed", False), ("Operator", False), ("operator\n", False),
        ("operator\u200b", False),
    ):  # fmt: skip
        fake.asked.clear()
        asked = fake.ask(steps=[ENABLE], asked_by=name).moved("rejected", name)
        reader.request(asked)
        inside = page.js("[...document.querySelectorAll('.content .client-text')].length")
        assert inside == (1 if plain else 3), name
        reader.requests_list("All")
        assert page.js("document.querySelectorAll('.content .client-text').length") == (
            1 if plain else 2
        )


WORDS = [
    ("HR  docs ", "HR [U+0020]docs[U+0020]"),
    ("a\u00adb\u3164c\ufe0f\u2800\u00a0", "a[U+00AD]b[U+3164]c[U+FE0F][U+2800][U+00A0]"),
    ("\U000e0041", "[U+E0041]"),
    ("a\nb", "a[U+000A]b"),
    ("a[U+000A]b", "a[U+005B]U+000A]b"),
    ("a[1] [U+x] b", "a[1] [U+x] b"),
]


def test_the_older_views_write_it_out_too(reader: Reader, page: Page, fake: RequestConsole) -> None:
    """``words`` in a sentence of the page: a schedule that it has no words for."""
    for name, shown in WORDS:
        fake.row("team-share").schedule = name
        reader.sources_again()
        assert f"File share · cron {shown} (UTC)" in page.texts(".source-title .secondary")
