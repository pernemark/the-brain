"""Criterion 10 of M04-4: ``WebConnector.permissions``, the security-critical core of the item.

``public`` is given only for a URL in normal form, in the current scope, allowed by robots, whose
latest observation on the instance is an anonymous 2xx answer. Every host is under ``.test`` and
every page is synthetic.
"""

from __future__ import annotations

from datetime import timedelta
from uuid import uuid4

import pytest

from brain.connectors.web import identity_policy, polite_fetch
from brain.connectors.web.budget_calc import BATCH_BYTES
from brain.connectors.web.observation_calc import MAX_CALL_OBSERVATIONS, Observations
from brain.connectors.web.url_policy import WebUrl, normalise
from brain.core import connector_api
from brain.testing.connector_contract import ContractFailure
from brain.testing.connector_contract_evidence import check_evidence

from .crawl_support import (
    ROBOTS_OPEN,
    SHUT,
    SITE,
    Page,
    Web,
    drain,
    html,
    redirect,
    status,
    text,
    web,
)
from .site_support import START

pytestmark = pytest.mark.anyio

PUBLIC = frozenset({connector_api.PUBLIC})


def ref(raw: str, revision: str | None = None) -> connector_api.ItemRef:
    url = normalise(raw)
    path = identity_policy.item_path(url) if isinstance(url, WebUrl) else "site.test/x"
    return connector_api.ItemRef(raw, path, revision)


def principals(evidence: connector_api.PermissionEvidence) -> frozenset[str]:
    return frozenset(principal.value for principal in evidence.principals)


def pages() -> dict[str, Page]:
    return {
        f"{SITE}/robots.txt": text("User-agent: *\nDisallow: /private/\n"),
        f"{SITE}/": html(
            "/a",
            "/b",
            "/dup",
            "/gone",
            "/denied",
            "/moved",
            "/noindex",
            "/failed",
            "/refused",
            "/big",
            f"{SHUT}/s",
        ),
        f"{SITE}/a": html(title="A"),
        f"{SITE}/b": html(title="B"),
        f"{SITE}/dup": html(title="A"),
        f"{SITE}/gone": status(404),
        f"{SITE}/denied": status(401),
        f"{SITE}/moved": redirect("/a"),
        f"{SITE}/noindex": html(head='<meta name="robots" content="noindex">'),
        f"{SITE}/failed": status(500),
        f"{SITE}/refused": redirect("http://site.test/a"),
        f"{SITE}/big": text("x" * 5000),
        f"{SITE}/private/p": html(title="P"),
        f"{SHUT}/s": html(title="Shut"),
    }


def site(**config: object) -> Web:
    include = {"include": [{"host": "site.test"}, {"host": "shut.test"}]}
    return web(pages(), include | config, max_item_bytes=4000)


def assert_public(evidence: connector_api.PermissionEvidence) -> None:
    assert type(evidence) is connector_api.PermissionEvidence
    assert evidence.at_one_moment is True  # one answer says all of it (M12-104)
    assert principals(evidence) == PUBLIC
    connector_api.check_namespaces(evidence, frozenset())
    check_evidence(evidence, "page", frozenset(), PUBLIC, denied=False)


async def test_public_after_changes_with_no_request() -> None:
    w = site()
    connector = w.connector()
    await drain(connector, w.source)
    w.reset_requests()
    w.clock.wall += timedelta(minutes=5)
    evidence = await connector.permissions(w.source, ref(f"{SITE}/a"))
    assert_public(evidence)
    assert evidence.read_at < w.clock.wall
    assert w.asked() == []


async def test_public_with_one_request_on_a_fresh_instance() -> None:
    w = site()
    evidence = await w.connector().permissions(w.source, ref(f"{SITE}/a"))
    assert_public(evidence)
    assert evidence.read_at == START
    assert w.asked() == [f"{SITE}/robots.txt", f"{SITE}/a"]


async def test_a_new_pass_drops_the_previous_pass_observations() -> None:
    # /b answered 2xx in the first pass; the second pass no longer reaches it and /b now answers
    # 401, so permissions must ask again and never say public from the first pass's observation
    w = site()
    connector = w.connector()
    await drain(connector, w.source)
    w.transport.pages[f"{SITE}/"] = html("/a")
    w.transport.pages[f"{SITE}/b"] = status(401)
    await drain(connector, w.source)
    w.reset_requests()
    with pytest.raises(connector_api.ItemDenied):
        await connector.permissions(w.source, ref(f"{SITE}/b"))
    assert w.asked() == [f"{SITE}/b"]


def test_call_observations_are_capped_and_pass_observations_kept() -> None:
    observed = Observations()
    observed.observe(f"{SITE}/pass", "item", START, call=False)
    observed.observe(f"{SITE}/first-call", "item", START, call=True)
    for n in range(MAX_CALL_OBSERVATIONS - 1):
        observed.observe(f"{SITE}/c{n}", "item", START, call=True)
    assert observed.get(f"{SITE}/first-call") == ("item", START)  # at the cap: all kept
    observed.observe(f"{SITE}/one-more", "item", START, call=True)
    assert observed.get(f"{SITE}/first-call") is None  # the oldest call observation is evicted
    assert f"{SITE}/first-call" not in observed
    assert observed.get(f"{SITE}/c0") == ("item", START)
    assert observed.get(f"{SITE}/one-more") == ("item", START)
    assert observed.get(f"{SITE}/pass") == ("item", START)  # a pass observation is never evicted


async def test_an_evicted_call_observation_is_asked_again() -> None:
    w = site()
    connector = w.connector()
    assert_public(await connector.permissions(w.source, ref(f"{SITE}/a")))
    for n in range(MAX_CALL_OBSERVATIONS):
        w.transport.pages[f"{SITE}/c{n}"] = html(title="C")
        await connector.permissions(w.source, ref(f"{SITE}/c{n}"))
    w.transport.pages[f"{SITE}/a"] = status(401)
    w.reset_requests()
    with pytest.raises(connector_api.ItemDenied):
        await connector.permissions(w.source, ref(f"{SITE}/a"))
    assert w.asked() == [f"{SITE}/a"]


async def test_a_duplicate_is_public() -> None:
    w = site()
    connector = w.connector()
    await drain(connector, w.source)
    assert_public(await connector.permissions(w.source, ref(f"{SITE}/dup")))


@pytest.mark.parametrize(
    ("path", "error"),
    [
        ("/gone", connector_api.ItemGone),
        ("/moved", connector_api.ItemGone),
        ("/noindex", connector_api.ItemGone),
        ("/denied", connector_api.ItemDenied),
        ("/failed", connector_api.PermissionUnknown),
        ("/refused", connector_api.ItemGone),
        (f"{SHUT}/s", connector_api.PermissionUnknown),
        ("/big", connector_api.PermissionUnknown),
    ],
)
@pytest.mark.parametrize("observed_by_the_pass", [True, False])
async def test_each_row(path: str, error: type[Exception], observed_by_the_pass: bool) -> None:
    w = site()
    connector = w.connector()
    if observed_by_the_pass:
        await drain(connector, w.source)
        w.reset_requests()
    with pytest.raises(error):
        await connector.permissions(w.source, ref(path if path.startswith(SHUT) else SITE + path))
    if observed_by_the_pass:
        assert w.asked() == []


async def test_a_page_public_in_an_earlier_pass_and_401_now() -> None:
    w = site()
    connector = w.connector()
    _, checkpoint = await drain(connector, w.source)
    assert_public(await connector.permissions(w.source, ref(f"{SITE}/a")))
    w.transport.pages[f"{SITE}/a"] = status(401)
    await drain(connector, w.source, checkpoint.value)
    with pytest.raises(connector_api.ItemDenied):
        await connector.permissions(w.source, ref(f"{SITE}/a"))
    with pytest.raises(connector_api.ItemDenied):
        await w.connector().permissions(w.source, ref(f"{SITE}/a"))


@pytest.mark.parametrize(
    ("later", "error"),
    [
        (status(401), connector_api.ItemDenied),
        (status(403), connector_api.ItemDenied),
        (status(404), connector_api.ItemGone),
    ],
)
async def test_a_later_fetch_answer_replaces_the_pass_observation(
    later: Page, error: type[Exception]
) -> None:
    big = BATCH_BYTES + 1
    site_pages = {
        f"{SITE}/robots.txt": ROBOTS_OPEN,
        f"{SITE}/": html("/huge"),
        f"{SITE}/huge": text("h" * big),
    }
    w = web(site_pages, max_item_bytes=2 * big)
    connector = w.connector()
    batch = await connector.changes(w.source, None)
    change = next(c for c in batch.changes if c.external_id == f"{SITE}/huge")
    huge = ref(change.external_id, change.source_revision)
    w.transport.pages[f"{SITE}/huge"] = later
    w.reset_requests()
    with pytest.raises(error):
        await connector.fetch(w.source, huge)
    assert w.asked() == [f"{SITE}/huge"]  # not held: it did not fit BATCH_BYTES
    w.reset_requests()
    for _ in range(3):
        with pytest.raises(error):
            await connector.permissions(w.source, huge)
    assert w.asked() == []
    w.transport.pages[f"{SITE}/huge"] = text("back")
    assert (await connector.fetch(w.source, huge)).content == b"back"
    assert_public(await connector.permissions(w.source, huge))


async def test_a_later_permissions_request_replaces_an_older_one() -> None:
    w = site()
    connector = w.connector()
    assert_public(await connector.permissions(w.source, ref(f"{SITE}/b")))
    w.transport.pages[f"{SITE}/b"] = status(403)
    assert_public(await connector.permissions(w.source, ref(f"{SITE}/b")))  # no new request
    with pytest.raises(connector_api.ItemDenied):
        await connector.fetch(w.source, ref(f"{SITE}/b"))
    with pytest.raises(connector_api.ItemDenied):
        await connector.permissions(w.source, ref(f"{SITE}/b"))


async def test_a_failed_later_request_is_not_public() -> None:
    w = site()
    connector = w.connector()
    await drain(connector, w.source)
    w.transport.pages[f"{SITE}/a"] = status(500)
    with pytest.raises(connector_api.ConnectorError):
        await connector.fetch(w.source, ref(f"{SITE}/a"))
    with pytest.raises(connector_api.PermissionUnknown):
        await connector.permissions(w.source, ref(f"{SITE}/a"))


@pytest.mark.parametrize(
    "raw",
    ["https://far.test/a", "https://other.test/a", f"{SITE}/private/p"],
)
async def test_out_of_scope_or_disallowed_is_unknown(raw: str) -> None:
    w = site()
    with pytest.raises(connector_api.PermissionUnknown):
        await w.connector().permissions(w.source, ref(raw))
    assert raw not in w.asked()


async def test_an_excluded_url_is_unknown_even_after_a_public_observation() -> None:
    w = site()
    connector = w.connector()
    await drain(connector, w.source)
    narrowed = web(
        pages(),
        {"exclude": [{"host": "site.test", "path_prefix": "/a"}]},
        max_item_bytes=4000,
        source_id=w.source.id,
    )
    with pytest.raises(connector_api.PermissionUnknown):
        await connector.permissions(narrowed.source, ref(f"{SITE}/a"))


async def test_an_excluded_page_on_a_port_of_its_own_is_never_asked_for() -> None:
    """Criterion 1 of M12-47: only a seed and an exclude rule without a port."""
    base = "http://site.test:8088"
    shut = f"{base}/private/p"
    source_id = uuid4()
    w = web(
        {
            f"{base}/": html("/a", "/private/p"),
            f"{base}/a": html(title="A"),
            shut: html(title="P"),
        },
        source_id=source_id,
        allow=[
            {
                "sources": [str(source_id)],
                "host": "site.test",
                "ports": [8088],
                "networks": ["100.128.0.0/16"],
            }
        ],
    )
    # Only a seed and the rule: no ``include``.
    config = {name: value for name, value in w.source.config.items() if name != "include"}
    config |= {"seeds": [{"url": f"{base}/"}], "exclude": [{"path_prefix": "/private/"}]}
    source = connector_api.Source(
        source_id, "web", config, w.source.secrets, limits=w.source.limits, fetcher=w.source.fetcher
    )
    connector = w.connector()
    batches, _ = await drain(connector, source)
    assert {c.external_id for b in batches for c in b.changes} == {f"{base}/", f"{base}/a"}
    found = await w.connector().discover(source)
    assert {item.ref.external_id for item in found.items} == {f"{base}/", f"{base}/a"}
    for instance in (connector, w.connector()):
        assert_public(await instance.permissions(source, ref(f"{base}/a")))
        with pytest.raises(connector_api.PermissionUnknown):
            await instance.permissions(source, ref(shut))
        with pytest.raises(connector_api.ItemGone):
            await instance.fetch(source, ref(shut))
    assert f"{base}/a" in w.asked()
    assert shut not in w.asked()


async def test_robots_disallowing_later_makes_it_unknown() -> None:
    w = site()
    connector = w.connector()
    await drain(connector, w.source)
    w.transport.pages[f"{SITE}/robots.txt"] = text("User-agent: *\nDisallow: /a\n")
    fresh = w.connector()
    with pytest.raises(connector_api.PermissionUnknown):
        await fresh.permissions(w.source, ref(f"{SITE}/a"))


@pytest.mark.parametrize("robots", [status(503), status(500), status(429)])
async def test_an_unreachable_robots_txt_is_unknown(robots: Page) -> None:
    w = web(pages() | {f"{SITE}/robots.txt": robots})
    with pytest.raises(connector_api.PermissionUnknown):
        await w.connector().permissions(w.source, ref(f"{SITE}/a"))
    assert f"{SITE}/a" not in w.asked()


@pytest.mark.parametrize(
    "raw",
    [
        "HTTPS://Site.test/a",
        f"{SITE}/./a",
        f"{SITE}/a#x",
        f"{SITE}/%61",
        "https://site.test:443/a",
        "site.test/a",
    ],
)
async def test_an_id_not_in_normal_form_is_unknown(raw: str) -> None:
    w = site()
    connector = w.connector()
    await drain(connector, w.source)
    w.reset_requests()
    with pytest.raises(connector_api.PermissionUnknown):
        await connector.permissions(w.source, connector_api.ItemRef(raw, "site.test/a", None))
    assert w.asked() == []


async def test_fetch_failed_is_unknown() -> None:
    w = web({f"{SITE}/robots.txt": ROBOTS_OPEN})
    with pytest.raises(connector_api.PermissionUnknown):
        await w.connector().permissions(w.source, ref(f"{SITE}/missing"))


async def test_fetch_refused_is_unknown() -> None:
    w = site()
    with pytest.raises(connector_api.PermissionUnknown):
        await w.connector().permissions(w.source, ref(f"{SHUT}/s"))
    assert f"{SHUT}/robots.txt" in w.asked()
    assert f"{SHUT}/s" not in w.asked()


async def test_host_unavailable_is_unknown() -> None:
    w = web(
        {f"{SITE}/robots.txt": ROBOTS_OPEN, f"{SITE}/a": status(503, (("Retry-After", "100000"),))}
    )
    with pytest.raises(connector_api.PermissionUnknown):
        await w.connector().permissions(w.source, ref(f"{SITE}/a"))


async def test_an_unexpected_error_propagates(monkeypatch: pytest.MonkeyPatch) -> None:
    class Unexpected(Exception):
        pass

    async def explode(self: object, *args: object, **kwargs: object) -> None:
        raise Unexpected

    w = site()
    connector = w.connector()
    await connector.permissions(w.source, ref(f"{SITE}/b"))  # robots.txt is loaded
    monkeypatch.setattr(polite_fetch.PoliteFetcher, "get", explode)
    with pytest.raises(Unexpected):
        await connector.permissions(w.source, ref(f"{SITE}/a"))


async def test_the_evidence_passes_check_namespaces() -> None:
    w = site()
    evidence = await w.connector().permissions(w.source, ref(f"{SITE}/a"))
    connector_api.check_namespaces(evidence, frozenset())
    registry = connector_api.Registry()
    registry.register("web", lambda: w.connector())
    checked = registry.get("web")()
    assert_public(await checked.permissions(w.source, ref(f"{SITE}/a")))


async def test_denied_not_public_rule() -> None:
    """The kit's rule on its own: a denied page never gives evidence the rule refuses."""
    w = site()
    connector = w.connector()
    for path in ("/denied", "/a"):
        denied = path == "/denied"
        try:
            evidence = await connector.permissions(w.source, ref(SITE + path))
        except connector_api.ItemDenied:
            assert denied
            continue
        check_evidence(evidence, path, frozenset(), None, denied=denied)
    public = await connector.permissions(w.source, ref(f"{SITE}/a"))
    with pytest.raises(ContractFailure):
        check_evidence(public, "a", frozenset(), None, denied=True)


async def test_read_at_lies_between_the_observation_and_the_call() -> None:
    w = site()
    connector = w.connector()
    await drain(connector, w.source)
    observed = w.clock.wall
    w.clock.wall += timedelta(hours=1)
    evidence = await connector.permissions(w.source, ref(f"{SITE}/a"))
    assert START <= evidence.read_at <= observed <= w.clock.wall
