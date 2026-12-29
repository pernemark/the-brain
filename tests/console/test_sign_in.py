"""The policy, the token and the sessions (``docs/work/M13-9.md`` criteria 2 and 3)."""

from __future__ import annotations

import json

import pytest

from tests.console.fake import FakeConsole
from tests.console.operator import COUNT, Operator
from tests.console.page import Page
from tests.console.stub import TOKEN, Answer, Stub, refusal

CANARY = "canary-operator-token-abcdefghijklmnop"
# Everywhere in the page where a value could stay, as one text.
EVERYWHERE = """
(async () => {
  const seen = new Set();
  const names = [];
  for (const key of Object.getOwnPropertyNames(window)) {
    let value;
    try { value = window[key]; } catch { continue; }
    if (typeof value === "string") names.push(value);
    if (typeof value === "function") names.push(String(value));
    if (value && typeof value === "object" && !seen.has(value)) {
      seen.add(value);
      try { names.push(JSON.stringify(value) ?? ""); } catch { /* cyclic */ }
    }
  }
  return JSON.stringify({
    names,
    url: location.href,
    state: history.state,
    cookies: document.cookie,
    local: { ...localStorage },
    session: { ...sessionStorage },
    databases: await indexedDB.databases(),
    caches: await caches.keys(),
    title: document.title,
    document: document.documentElement.outerHTML,
    values: [...document.querySelectorAll("input, textarea, select")].map((e) => e.value),
  });
})()
"""


def everywhere(page: Page) -> str:
    return str(page.js(EVERYWHERE)) + "\n".join(page.console)


def test_every_view_runs_under_the_policy(operator: Operator, page: Page) -> None:
    """The page fixture fails on a violation; this visits each view and each kind of message."""
    for hash_ in ("#/add", "#/", "#/nowhere", "#/sources/1", "#/sources/1/edit"):
        operator.go(hash_)
    assert page.exists(".source-card")
    row = operator.fake.row("team-share")
    operator.edit(row)
    operator.detail(row)
    page.click("Test connection")
    page.wait_text("Test passed")
    page.click("Sync now")
    page.wait_text("is queued")
    operator.stub.once("POST", ".*/disable", Answer(503, {}))
    page.click(None, ".switch")
    page.wait("document.querySelector('.is-failure')")


def test_the_browser_reports_what_the_policy_refuses(page: Page) -> None:
    """The control: the same browser reports an HTML write and an inline script."""
    page.expect_errors = True
    with pytest.raises(AssertionError, match="TrustedHTML"):
        page.js("(() => { document.body.innerHTML = '<b>x</b>'; })()")
    page.js(
        "(() => { const s = document.createElement('script');"
        " s.append('window.ran = true'); document.head.append(s); })()"
    )
    page.wait("true")
    assert page.js("window.ran === undefined")
    text = "\n".join(page.errors)
    assert "require-trusted-types-for" in text
    assert "policy violation: script-src" in text or "TrustedScript" in text


def test_the_sign_in_accepts_and_refuses(page: Page, stub: Stub, fake: FakeConsole) -> None:
    operator = Operator(page, stub, fake)
    for bad in (
        "short",
        "x" * 31,
        "x" * 40 + " y",
        "x" * 4097,
        "ümlaut" * 8,
        "x" * 20 + "=" + "y" * 20,
    ):
        page.fill("Operator token", bad)
        page.click("Sign in", "button")
        page.wait_text("That is not an operator token.")
        assert page.value("Operator token") == ""
    assert stub.requests == []
    page.fill("Operator token", "y" * 40)
    page.click("Sign in", "button")
    page.wait_text("That token was not accepted.")
    assert page.value("Operator token") == ""
    assert page.js("document.activeElement.type") == "password"
    stub.once("GET", "api/sources", Answer(403, b""))
    page.fill("Operator token", TOKEN)
    page.click("Sign in", "button")
    page.wait_text("This token is valid but its identity is not an enabled operator.")
    stub.once("GET", "api/sources", Answer(200, b"not json"))
    page.fill("Operator token", TOKEN)
    page.key("Enter")
    page.wait_text("could not be read")
    assert page.exists(".sign-in")
    operator.sign_in()
    assert page.exists(".source-card")


def test_the_longest_token_is_accepted(page: Page, stub: Stub, fake: FakeConsole) -> None:
    stub.token = "a.b_c~d+e/f-" * 341 + "=="
    assert len(stub.token) <= 4096
    Operator(page, stub, fake).sign_in()


def test_the_requests_and_where_the_token_is(page: Page, stub: Stub, fake: FakeConsole) -> None:
    stub.token = CANARY
    operator = Operator(page, stub, fake)
    operator.sign_in()
    row = fake.row("platform-repos")
    for hash_ in (f"#/sources/{row.id}", f"#/sources/{row.id}/edit", "#/add", "#/"):
        operator.go(hash_)
        assert CANARY not in everywhere(page), hash_
    operator.flip("platform-repos")
    page.wait_text("platform-repos is off.")
    assert CANARY not in everywhere(page)
    assert len(stub.requests) > 5
    for request in stub.requests:
        assert request.headers["authorization"] == f"Bearer {CANARY}"
        rest = {k: v for k, v in request.headers.items() if k != "authorization"}
        assert CANARY not in json.dumps(rest) + request.path + request.body.decode()
        assert "cookie" not in rest
        assert "referer" not in rest


def test_a_redirect_is_not_followed(operator: Operator, page: Page, stub: Stub) -> None:
    stub.once("POST", ".*/enable|.*/disable", Answer(307, b"", {"Location": "/api/elsewhere"}))
    operator.flip("docs-site")
    page.wait_text("The connection was lost.")
    assert not any("elsewhere" in line for line in stub.lines())


def test_a_reload_asks_again(operator: Operator, page: Page, stub: Stub) -> None:
    operator.add()
    stub.forget()
    page.call("Page.reload")
    page.wait("document.querySelector('.sign-in')")
    assert stub.requests == []
    page.tick()
    page.js("void (location.hash = '#/')")
    page.wait("location.hash === '#/'")
    assert stub.requests == []


@pytest.mark.parametrize("view", ["list", "detail", "form"])
def test_sign_out_leaves_nothing_even_for_a_late_answer(
    view: str, operator: Operator, page: Page, stub: Stub, fake: FakeConsole
) -> None:
    row = fake.row("platform-repos")
    hash_ = {"list": "#/", "detail": f"#/sources/{row.id}", "form": f"#/sources/{row.id}/edit"}[
        view
    ]
    operator.go(hash_)
    if view == "form":
        page.fill("Access token", "typed-credential")
        page.fill("Sync schedule", "7 7 7 7 7")
        gate = stub.hold("PUT", ".*")
        operator.press_main()
    else:
        gate = stub.hold("GET", "api/sources.*")
        page.tick()
    gate.wait_arrived()
    page.click("Sign out")
    page.wait("document.querySelector('.sign-in')")

    def clean() -> None:
        text = everywhere(page)
        for part in (
            "platform-repos",
            "github.example.org",
            "console:token",
            "typed-credential",
            "7 7 7 7 7",
            row.id,
        ):
            assert part not in text, part

    clean()
    stub.forget()
    gate.release()
    page.quiet()
    clean()
    page.tick()
    assert stub.requests == []
    assert page.js("document.title") == "Sign in · The Brain"
    operator.sign_in()
    assert page.exists(".source-card")


def test_a_401_asks_again_over_the_view(operator: Operator, page: Page, stub: Stub) -> None:
    operator.sources()
    stub.once("POST", ".*", Answer(401, {}))
    operator.flip("docs-site")
    page.wait("document.querySelector('dialog .sign-in')")
    assert page.js("document.querySelector('#app').inert")
    assert page.exists(".source-card")
    page.key("Escape")
    page.key("Escape")
    assert page.js("document.querySelector('dialog').open")
    stub.forget()
    page.tick()
    page.quiet()
    assert stub.requests == []
    page.fill("Operator token", "y" * 40)
    page.click("Sign in", "button")
    page.wait_text("That token was not accepted.")
    stub.forget()
    operator.sign_in()
    assert not page.exists("dialog")
    # The click that was refused is not sent again.
    assert sorted(stub.lines()) == [COUNT, "GET api/sources"]
    page.tick()
    page.wait("true")
    operator.flip("docs-site")
    page.wait_text("docs-site is off.")


UNDECIDED = Answer(503, {"detail": "unavailable"})
"""What the operator check answers when it could not read its token in time (M12-103)."""
AGAIN = "The service is not ready. Try again in a moment."


def test_a_token_that_was_not_judged_in_time_ends_no_session(
    page: Page, stub: Stub, fake: FakeConsole
) -> None:
    """At the sign-in, the lists, a refresh and the writes: the page says to try again, or that it
    could not refresh, and the next request has the same token without a new sign-in."""
    operator = Operator(page, stub, fake)
    stub.once("GET", "api/sources", UNDECIDED)
    page.fill("Operator token", TOKEN)
    page.click("Sign in", "button")
    page.wait_text(AGAIN)
    assert "not accepted" not in page.visible_text()
    operator.sign_in()

    def kept() -> None:
        page.quiet()
        assert not page.exists(".sign-in")
        assert stub.requests[-1].headers["authorization"] == f"Bearer {TOKEN}"
        page.js("document.querySelectorAll('#toasts button').forEach((each) => each.click())")
        page.wait("!document.querySelector('#toasts button')")  # so the next text is a new one

    stub.once("GET", "api/sources", UNDECIDED)
    page.tick()
    page.wait_text("Could not refresh.")
    kept()
    for hash_, asked in (("#/", "api/sources"), (f"#/sources/{fake.row('docs-site').id}", ".*")):
        operator.go("#/none-such")
        stub.once("GET", asked, UNDECIDED)
        operator.go(hash_)
        page.wait_text(AGAIN)
        kept()
        page.click("Try again")
        page.wait("!document.querySelector('.load-failure')")
        operator.settled()
    operator.sources()
    stub.once("POST", ".*/disable", UNDECIDED)
    operator.flip("docs-site")
    page.wait_text(AGAIN)
    kept()
    assert operator.card("docs-site")["on"] is True
    operator.flip("docs-site")
    page.wait_text("docs-site is off.")
    row = fake.row("platform-repos")
    operator.edit(row)
    page.fill("Sync schedule", "7 7 * * *")
    stub.once("PUT", "api/sources/[^/]+", UNDECIDED)
    operator.press_main()
    page.wait_text(AGAIN)
    kept()
    assert page.value("Sync schedule") == "7 7 * * *"
    operator.idle()
    operator.press_main()
    page.wait_text("platform-repos is saved")
    kept()


def test_a_late_401_does_not_end_a_newer_sign_in(
    operator: Operator, page: Page, stub: Stub
) -> None:
    """The stub sends the old session's 401 after the new sign-in; the page keeps the new one."""
    gate = stub.hold("POST", ".*/disable", Answer(401, {}))
    operator.flip("docs-site")
    gate.wait_arrived()
    page.click("Sign out")
    page.wait("document.querySelector('.sign-in')")
    operator.sign_in()
    gate.release()
    page.quiet()
    assert not page.exists(".sign-in")
    operator.flip("platform-repos")
    page.wait_text("platform-repos is off.")


def test_answers_are_dropped_by_the_session_not_only_by_the_abort(
    page: Page, stub: Stub, fake: FakeConsole
) -> None:
    """With `abort` made to do nothing, a late answer and a late 401 still change nothing."""
    page.js("(() => { AbortController.prototype.abort = () => {}; })()")
    operator = Operator(page, stub, fake)
    operator.sign_in()
    answer = stub.hold("POST", ".*/disable")
    operator.flip("docs-site")
    answer.wait_arrived()
    page.click("Sign out")
    late = stub.hold("GET", "api/sources", Answer(401, {}))
    page.wait("document.querySelector('.sign-in')")
    page.fill("Operator token", TOKEN)
    page.click("Sign in", "button")
    late.release()
    page.wait_text("That token was not accepted.")
    operator.sign_in()
    second = stub.hold("POST", ".*/disable", Answer(401, {}))
    operator.flip("platform-repos")
    second.wait_arrived()
    page.click("Sign out")
    page.wait("document.querySelector('.sign-in')")
    operator.sign_in()
    answer.release()
    second.release()
    page.quiet()
    assert not page.exists(".sign-in")
    assert operator.toasts() == []
    operator.flip("team-share")
    page.wait_text("team-share is off.")


def test_a_401_in_a_save_sequence_ends_the_sequence(
    operator: Operator, page: Page, stub: Stub, fake: FakeConsole
) -> None:
    row = fake.row("platform-repos")
    row.settings["private_key_ref"] = "console:private_key"
    operator.edit(row)
    page.fill("Access token", "first-secret")
    page.fill("Credential 1 of 2", "second-secret")
    stub.once("PUT", ".*/credentials/private_key", Answer(401, {}))
    operator.press_main()
    page.wait("document.querySelector('dialog .sign-in')")
    before = operator.write_lines()
    operator.sign_in()
    page.quiet()
    assert operator.write_lines() == before
    assert page.value("Access token") == page.value("Credential 1 of 2") == ""


def test_an_answer_of_a_view_that_was_left_is_not_used(
    operator: Operator, page: Page, stub: Stub, fake: FakeConsole
) -> None:
    first, second = fake.row("platform-repos"), fake.row("team-share")
    gate = stub.hold("GET", f"api/sources/{first.id}")
    page.js("void (location.hash = $0)", f"#/sources/{first.id}")
    gate.wait_arrived()
    page.js("void (location.hash = $0)", f"#/sources/{second.id}")
    page.wait("document.querySelector('#band h1').textContent === 'team-share'")
    gate.release()
    page.quiet()
    assert page.text("#band h1") == "team-share"
    assert "platform-repos" not in page.visible_text()


def test_a_view_that_never_loaded_can_be_tried_again(
    operator: Operator, page: Page, stub: Stub, fake: FakeConsole
) -> None:
    row = fake.row("team-share")
    stub.once("GET", ".*", refusal(404, "not_found", "There is no such source."))
    operator.detail(row)
    page.wait_text("There is no such source.")
    stub.once("GET", ".*", Answer(401, {}))
    page.click("Try again")
    page.wait("document.querySelector('dialog .sign-in')")
    operator.sign_in()
    page.wait_text("Not loaded: the sign-in ended.")
    page.click("Try again")
    page.wait_text("Recent runs")
