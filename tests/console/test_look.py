"""Colours, sizes, the keyboard, the accessibility tree and motion (criterion 13)."""

from __future__ import annotations

import re
from typing import Any

import pytest

from tests.console.fake import FAILED, FakeConsole, Row, run
from tests.console.operator import Operator
from tests.console.page import Page
from tests.console.review_support import draft, opened, origin, reviewed, user
from tests.console.stub import Answer, Stub, refusal

# Every element with text of its own: its colour, the colours behind it from the inside out, and
# whether it is disabled (WCAG exempts a disabled control).
COLOURS = """
[...document.querySelectorAll('body *')].filter((e) =>
  e.checkVisibility({ opacityProperty: true, visibilityProperty: true })
  && [...e.childNodes].some((n) => n.nodeType === 3 && n.textContent.trim() !== '')
  && !e.matches(':disabled') && !e.closest('legend')).map((e) => {
  const behind = [];
  for (let at = e; at; at = at.parentElement) behind.push(getComputedStyle(at).backgroundColor);
  return [e.textContent.trim().slice(0, 40), getComputedStyle(e).color, behind];
})
"""


def _channels(colour: str) -> tuple[float, float, float, float]:
    found = [float(part) for part in re.findall(r"[\d.]+", colour)]
    return found[0], found[1], found[2], found[3] if len(found) > 3 else 1.0


def _over(front: str, back: tuple[float, float, float]) -> tuple[float, float, float]:
    red, green, blue, alpha = _channels(front)
    mixed = [alpha * a + (1 - alpha) * b for a, b in zip((red, green, blue), back, strict=True)]
    return mixed[0], mixed[1], mixed[2]


def _luminance(colour: tuple[float, float, float]) -> float:
    linear = [
        c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4
        for c in (channel / 255 for channel in colour)
    ]
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


def ratio(front: str, behind: list[str]) -> float:
    ground = (255.0, 255.0, 255.0)
    for colour in reversed(behind):
        ground = _over(colour, ground)
    light, dark = sorted((_luminance(_over(front, ground)), _luminance(ground)), reverse=True)
    return (light + 0.05) / (dark + 0.05)


def low_contrast(page: Page) -> list[Any]:
    return [
        (text, colour, behind[0], round(ratio(colour, behind), 2))
        for text, colour, behind in page.js(COLOURS)
        if ratio(colour, behind) < 4.5
    ]


def test_the_contrast_measure() -> None:
    assert round(ratio("rgb(255, 255, 255)", ["rgb(0, 0, 0)"]), 1) == 21.0
    assert ratio("rgb(119, 119, 119)", ["rgba(0, 0, 0, 0)", "rgb(255, 255, 255)"]) < 4.5


def _views(operator: Operator, stub: Stub) -> list[tuple[str, Any]]:
    """Each view in a state that shows as much as it can."""
    page, fake = operator.page, operator.fake
    share, wiki, gone = fake.row("team-share"), fake.row("eng-wiki"), fake.row("old")

    def the_list() -> None:
        operator.sources_again()
        page.click("Removed (1)")
        stub.once("POST", ".*/disable", Answer(503, {}))
        operator.flip("docs-site")
        page.wait("document.querySelector('.is-failure')")

    def detail() -> None:
        operator.sources_again()
        operator.detail(share)
        page.click("Test connection")
        page.wait("document.querySelector('.report.is-ok, .report.is-bad')")
        fake.report = FAILED

    def form() -> None:
        operator.edit(wiki)
        page.fill("Access token", "typed")
        stub.once("PUT", ".*", refusal(422, "invalid", "Not this value.", "value"))
        operator.press_main()
        page.wait("document.querySelector('.field-error:not([hidden])')")

    def dialog() -> None:
        operator.sources_again()
        operator.detail(share)
        page.js("document.querySelector('.hold').click()")
        page.wait("document.querySelector('dialog')?.open")

    def review() -> None:
        # An address that cannot be read, a link, a credential of another source, and a warning.
        row = next((row for row in fake.rows if row.name == "client-draft"), None) or draft(fake)
        first = {**origin(), "understood": True, "written": "https://wiki.example.org"}
        entry = {**first, "use": "read", "written_cut": False, "path": None, "count": 2}
        entry["where"] = "settings.base_url"
        unread = {"understood": False, "scheme": None, "host": None, "port": None}
        used = {"name": "wiki_token", "use": "new", "used_by": [user("n" * 200)], "more": 0}
        reviewed(
            row,
            addresses=[entry, {**entry, "use": "link", **unread}],
            credentials=[used, {**used, "use": "first", "used_by": []}],
            valid=False,
        )
        operator.sources_again()
        operator.detail(row)
        page.click("Test connection")
        opened(page)

    def signed_out() -> None:
        operator.sources_again()
        operator.detail(share)
        page.click("Sign out")
        page.fill("Operator token", "short")
        page.key("Enter")
        page.wait("document.querySelector('.field-error:not([hidden])')")

    return [
        ("list", the_list),
        ("detail", detail),
        ("failed test", detail),
        ("form", form),
        ("removed", lambda: operator.detail(gone)),
        ("dialog", dialog),
        ("settings that nobody has confirmed", review),
        ("sign-in", signed_out),
    ]


@pytest.fixture
def full(operator: Operator, fake: FakeConsole) -> Operator:
    fake.rows.append(
        Row("old", "web", state="removed", removed_at="2026-12-01T10:00:00Z", credentials_left=True)
    )
    fake.row("docs-site").runs[1] |= {"status": "failed", "error_class": "TimeoutError"}
    fake.row("team-share").runs.append(
        run("backfill", "running", "2026-12-20T00:00:00Z", None, "A" * 60)
    )
    return operator


@pytest.mark.parametrize("dark", [False, True], ids=["light", "dark"])
def test_text_contrast_and_widths(dark: bool, full: Operator, page: Page, stub: Stub) -> None:
    page.media(dark=dark, reduced=True)
    for name, show in _views(full, stub):
        page.size(1280, 900)
        show()
        page.quiet()
        assert len(page.js(COLOURS)) > 3
        assert low_contrast(page) == [], name
        for width in (360, 768, 1280):
            page.size(width, 900)
            assert page.js(
                "(e => e.scrollWidth === e.clientWidth && e.clientWidth <= $0)"
                "(document.documentElement)",
                width,
            ), (name, width)
            small = page.js(
                "[...document.querySelectorAll('button, a, summary, input, select, textarea')]"
                ".filter(e => e.checkVisibility({ visibilityProperty: true })"
                " && !e.matches('.switch, .tabs input') && e.offsetHeight < 44)"
                ".map(e => [e.tagName, e.textContent, e.offsetHeight])"
            )
            assert small == [], (name, width)
            assert not page.js(
                "[...document.querySelectorAll('.switch, .tabs input')]"
                ".some(e => e.closest('label').offsetHeight < 44)"
            )


@pytest.mark.parametrize("dark", [False, True], ids=["light", "dark"])
def test_the_table_of_colours(dark: bool, full: Operator, page: Page) -> None:
    """Every row of decision 10, whether or not a view shows it now."""
    page.media(dark=dark)
    style = page.js(
        "(() => { const s = getComputedStyle(document.documentElement);"
        " return Object.fromEntries(['--ok', '--ok-text', '--neutral', '--neutral-text', '--warn',"
        " '--warn-text', '--bad', '--bad-text', '--surface', '--failed-text', '--removed',"
        " '--removed-text', '--secondary', '--text', '--page', '--field', '--field-line',"
        " '--muted'].map(n => [n, s.getPropertyValue(n).trim()])); })()"
    )

    def rgb(name: str) -> str:
        value = style[name].removeprefix("#")
        return "rgb({}, {}, {})".format(*(int(value[i : i + 2], 16) for i in (0, 2, 4)))

    if not dark:
        assert [style[name] for name in ("--ok", "--ok-text", "--failed-text", "--removed")] == [
            "#dff3e6",
            "#0f5c2c",
            "#b3372f",
            "#c22f25",
        ]
    for front, back in (
        ("--ok-text", "--ok"),
        ("--neutral-text", "--neutral"),
        ("--warn-text", "--warn"),
        ("--bad-text", "--bad"),
        ("--failed-text", "--surface"),
        ("--removed-text", "--removed"),
        ("--secondary", "--surface"),
        ("--text", "--surface"),
        ("--text", "--page"),
        ("--text", "--muted"),
        ("--secondary", "--page"),
        ("--ok-text", "--surface"),
    ):
        assert ratio(rgb(front), [rgb(back)]) >= 4.5, (front, back)
    # The line around a field and the switch: 3 to 1 for what shows where a control is.
    for back in ("--field", "--surface"):
        assert ratio(rgb("--field-line"), [rgb(back)]) >= 3, back
    # The switch's state is also in the text beside it.
    assert set(page.texts(".switch-state")) == {"On", "Off", "Draft"}


def test_the_keyboard_alone(operator: Operator, page: Page, fake: FakeConsole) -> None:
    """Tab reaches every control of each view, in order, each with a visible focus ring."""
    for hash_ in (
        "#/",
        f"#/sources/{fake.row('team-share').id}",
        f"#/sources/{fake.row('eng-wiki').id}/edit",
    ):
        operator.go("#/add")
        operator.go(hash_)
        expected = page.js(
            "(() => { const all = [...document.querySelectorAll('a, button, input, select,"
            ' textarea, summary, [tabindex="0"]\')].filter(e => e.checkVisibility({'
            " visibilityProperty: true }) && !e.disabled && !(e.type === 'radio' && !e.checked));"
            " all.forEach((e, i) => { e.dataset.place = i; }); return all.length; })()"
        )
        page.js("(() => { document.activeElement.blur(); window.scrollTo(0, 0); })()")
        seen = []
        for _ in range(expected + 1):  # the focus starts at the heading and passes the end once
            page.key("Tab")
            if page.js("document.activeElement === document.body"):
                continue
            place, ring = page.js(
                "(e => { const s = getComputedStyle(e.type === 'radio' ? e.parentElement : e);"
                " return [Number(e.dataset.place), s.outlineStyle !== 'none'"
                " && parseFloat(s.outlineWidth) >= 2]; })(document.activeElement)"
            )
            assert ring, (hash_, place)
            seen.append(place)
        assert sorted(seen) == list(range(expected)), hash_
    # Used with the keyboard: a filter, a switch, a link.
    operator.sources()
    page.focus(".tabs input")
    page.key("ArrowRight")
    page.key("ArrowRight")
    assert page.texts(".source-name") == ["eng-wiki", "issue-tracker"]
    page.key("ArrowLeft")
    page.focus(".switch")
    page.key(" ")
    page.wait_text("docs-site is off.")
    page.focus(".source-name", "platform-repos")
    page.key("Enter")
    page.wait("location.hash === $0", f"#/sources/{fake.row('platform-repos').id}")


def test_the_accessibility_tree(page: Page, stub: Stub, fake: FakeConsole) -> None:
    def one(role: str, name: str) -> dict[str, Any]:
        found = [node for node in page.tree() if (node["role"], node["name"]) == (role, name)]
        assert len(found) == 1, (role, name)
        return found[0]

    assert one("RootWebArea", "Sign in · The Brain")
    assert any(node["role"] == "status" for node in page.tree())  # before any message
    one("textbox", "Operator token")
    one("button", "Sign in")
    operator = Operator(page, stub, fake)
    operator.sign_in()
    one("RootWebArea", "Sources · The Brain")
    one("heading", "team-share")
    assert one("switch", "team-share On")["checked"] == "true"
    blocked = one("switch", "eng-wiki Off")
    assert blocked["disabled"] is True
    assert blocked["description"] == "Settings changed: approve again"
    one("radio", "Failing")
    one("group", "Show")
    stub.once("POST", ".*/disable", Answer(503, {}))
    operator.flip("docs-site")
    page.wait("document.querySelector('.is-failure')")
    assert any(node["role"] == "alert" for node in page.tree())
    row = fake.row("team-share")
    operator.detail(row)
    one("RootWebArea", "team-share · The Brain")
    one("switch", "team-share On")
    one("columnheader", "Error class")
    one("button", "Hold to remove")
    page.js("document.querySelector('.hold').click()")
    one("dialog", "Remove team-share?")
    page.key("Escape")
    operator.edit(row)
    one("RootWebArea", "Edit team-share · The Brain")
    for label in ("Name", "Type", "Sync schedule", "Reconcile schedule", "Settings"):
        one("textbox", label)
    operator.add()
    one("RootWebArea", "Add a source · The Brain")
    one("combobox", "Type")
    page.wait("document.querySelector('.secret')")
    one("textbox", "Access token")


def test_motion_and_reduced_motion(
    operator: Operator, page: Page, stub: Stub, fake: FakeConsole
) -> None:
    timing = (
        "[...document.querySelectorAll('.fx, .fx *')].flatMap(e => [null, '::before', '::after']"
        ".map(p => getComputedStyle(e, p))).flatMap(s => [s.transitionDuration, s.transitionDelay,"
        " s.animationDuration]).join().split(',').map(parseFloat)"
    )
    page.click("On")
    assert max(page.js(timing)) > 0.1
    page.media(reduced=True)
    assert max(page.js(timing)) < 0.001
    operator.detail(fake.row("team-share"))
    page.click("Sync now")
    page.wait_text("queued")
    assert max(page.js(timing)) < 0.001
    x, y = page.point(".hold")
    page.mouse("mouseMoved", x, y)
    page.mouse("mousePressed", x, y)
    page.wait("document.querySelector('.hold.is-holding')")
    assert (
        page.js("getComputedStyle(document.querySelector('.hold'), '::before').transitionDuration")
        == "1.4s"
    )
    page.mouse("mouseReleased", x, y)


def test_the_skeleton_only_for_a_slow_answer(operator: Operator, page: Page, stub: Stub) -> None:
    page.js(
        "(() => { window.seen = 0; new MutationObserver(() => {"
        " if (document.querySelector('.skeleton')) window.seen += 1; })"
        ".observe(document.body, { childList: true, subtree: true }); })()"
    )
    # The page's 200 ms are run by the test, so a slow machine does not change the outcome.
    page.js(
        "(() => { const real = window.setTimeout; window.waits = [];"
        " window.setTimeout = (run, ms, ...rest) => { if (ms === 200) { window.waits.push(run);"
        " return -1; } return real(run, ms, ...rest); }; })()"
    )
    operator.go("#/add")
    operator.sources()
    assert page.js("window.seen") == 0
    gate = stub.hold("GET", "api/sources")
    page.js("void (location.hash = '#/add')")
    gate.wait_arrived()
    assert page.js("document.querySelector('.handoff').getAttribute('aria-busy')") == "true"
    page.js("window.waits.at(-1)()")
    page.wait("document.querySelector('.skeleton')")
    gate.release()
    page.wait("document.querySelector('.content')")
    page.wait("!document.querySelector('.skeleton')")
    assert page.js("document.querySelector('.handoff').getAttribute('aria-busy')") == "false"
