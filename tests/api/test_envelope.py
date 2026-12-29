"""The result envelope: building, the one JSON form, D11 marking and the import boundary
(M10-2 criteria 3 to 8 and 10). Synthetic values only."""

from __future__ import annotations

import ast
import dataclasses
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from fastapi import Response

from brain.api import envelope as env
from brain.api.run_identity import RunContext
from brain.core.principals import Subject, parse_principal
from brain.extraction.anchors import LineAnchor
from brain.permissions.scope_policy import EffectiveScope
from brain.permissions.views import VisibleAsset

SRC = UUID("00000000-0000-4000-8000-0000000000a0")
REV1 = UUID("00000000-0000-4000-8000-0000000000b1")
REV2 = UUID("00000000-0000-4000-8000-0000000000b2")
WHEN = datetime(2026, 1, 2, 3, 4, 5, 678901, tzinfo=UTC)
PRINCIPAL = parse_principal("fake:team/org-a/alpha")
CANARY = "D11-CANARY"


def context(kind: str = "user", narrowed: bool = False) -> RunContext:
    subject = Subject(kind, "synthetic", [PRINCIPAL])  # type: ignore[arg-type]
    scope = EffectiveScope(frozenset({SRC}), subject.principals, narrowed)
    return RunContext(subject, scope, ("scope_incomplete",) if narrowed else ())


def item(n: int, **changes: Any) -> env.CitedItem:
    asset = VisibleAsset(
        id=UUID(int=0x100 + n),
        source_id=SRC,
        collection_id=None,
        path=f"docs/item-{n}.md",
        title=f"Item {n}",
        canonical_url=f"https://example.test/item-{n}",
        current_revision_id=REV1,
    )
    values: dict[str, Any] = {
        "asset": asset,
        "revision_id": REV1,
        "source_revision": f"v{n}",
        "captured_at": WHEN,
        "revision_link": None,
        "anchor": None,
        "content": f"content {n}",
        "newer_at_source": False,
        "inferred": False,
    }
    values.update(changes)
    return env.CitedItem(**values)


def uncitable(n: int = 9) -> env.CitedItem:
    base = item(n)
    return item(n, asset=dataclasses.replace(base.asset, canonical_url=None))


def body_of(ctx: RunContext, *items: env.CitedItem, more: bool = False) -> bytes:
    return env.render(env.build(ctx, items, more=more))


def test_user_run_with_full_scope_has_no_run_warning() -> None:
    assert env.build(context(), [item(1)]).warnings == ()


def test_run_warnings_by_run() -> None:
    assert env.build(context(narrowed=True), []).warnings == ("scope_incomplete",)
    assert env.build(context("service"), []).warnings == ("permission_unverified",)
    both = env.build(context("service", narrowed=True), [])
    assert both.warnings == ("scope_incomplete", "permission_unverified")


def test_item_warnings() -> None:
    older = item(1, revision_id=REV2)  # cited at a revision that is not the asset's current one
    assert env.build(context(), [older]).results[0].warnings == ("stale",)
    newer = item(1, newer_at_source=True, inferred=True)
    assert env.build(context(), [newer]).results[0].warnings == ("stale", "inferred")
    assert env.build(context(), [item(1)]).results[0].warnings == ()


def test_input_order_and_duplicates_are_kept() -> None:
    built = env.build(context(), [item(3), item(1), item(3), item(2)])
    assert [r.path for r in built.results] == [f"docs/item-{n}.md" for n in (3, 1, 3, 2)]


def test_uncitable_items_leave_no_trace() -> None:
    ctx = context()
    plain = body_of(ctx, item(1), item(2))
    assert body_of(ctx, item(1), uncitable(), item(2)) == plain
    assert body_of(ctx, uncitable(), item(1), item(2), uncitable()) == plain
    assert body_of(ctx, uncitable(), uncitable(8)) == body_of(ctx)
    assert json.loads(body_of(ctx, uncitable()))["more"] is False


@pytest.mark.parametrize(
    "build_args",
    [
        lambda: (object(), [item(1)]),
        lambda: (context(), "text"),
        lambda: (context(), {item(1)}),
        lambda: (context(), [object()]),
        lambda: (context(), [item(i) for i in range(env.MAX_RESULTS + 1)]),
        lambda: (context(), [item(1, asset=object())]),
        lambda: (context(), [item(1, content=b"x")]),
        lambda: (context(), [item(1, content="x" * (env.MAX_CONTENT_CHARS + 1))]),
        lambda: (context(), [item(1, source_revision="")]),
        lambda: (context(), [item(1, newer_at_source=1)]),
        lambda: (context(), [item(1, captured_at=datetime(2026, 1, 1))]),
        lambda: (
            context(),
            [item(1, asset=dataclasses.replace(item(1).asset, title=5))],  # type: ignore[arg-type]
        ),
    ],
)
def test_refused_inputs_have_one_fixed_text(build_args: Any) -> None:
    args = build_args()
    with pytest.raises(env.InvalidEnvelope) as caught:
        env.build(*args)
    assert str(caught.value) == "the envelope input is not valid"


@pytest.mark.parametrize("kind", ["user", "service"])
def test_partial_adds_scope_incomplete_once(kind: str) -> None:
    unverified = ["permission_unverified"] if kind == "service" else []
    for narrowed in (False, True):
        made = env.build(context(kind, narrowed), [], partial=True)
        assert list(made.warnings) == ["scope_incomplete", *unverified]
    assert list(env.build(context(kind), [], partial=False).warnings) == unverified


def test_partial_must_be_a_bool() -> None:
    with pytest.raises(env.InvalidEnvelope):
        env.build(context(), [], partial=1)  # type: ignore[arg-type]


def test_a_body_over_the_limit_is_too_large(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(env, "MAX_BODY_BYTES", 5)
    with pytest.raises(env.TooLarge):
        env.encode({"format": 1})
    with pytest.raises(env.InvalidEnvelope) as caught:
        env.encode({"a": float("nan")})
    assert type(caught.value) is env.InvalidEnvelope


def test_more_must_be_a_bool() -> None:
    with pytest.raises(env.InvalidEnvelope):
        env.build(context(), [], more=1)  # type: ignore[arg-type]


def test_reprs_show_no_source_text() -> None:
    shown = item(1, content=CANARY)
    assert repr(shown) == "<CitedItem>"
    built = env.build(context(), [shown])
    assert CANARY not in repr(built) + repr(built.results[0])


GOLDEN = (
    '{"format":1,"warnings":["permission_unverified"],"evidence":"untrusted","results":['
    '{"asset":"00000000-0000-0000-0000-000000000101","source":"00000000-0000-4000-8000-0000000000a0",'
    '"path":"docs/item-1.md","title":"Ítem <1>","citation":{"link":"https://example.test/item-1",'
    '"revision":"v1","revision_id":"00000000-0000-4000-8000-0000000000b1",'
    '"captured_at":"2026-01-02T03:04:05.678901Z","anchor":"lines=10-24"},"warnings":[],'
    '"content":"line \\"x\\"\u2028 å"},'
    '{"asset":"00000000-0000-0000-0000-000000000102","source":"00000000-0000-4000-8000-0000000000a0",'
    '"path":"docs/item-2.md","title":null,"citation":{"link":"https://example.test/item-2",'
    '"revision":"v2","revision_id":"00000000-0000-4000-8000-0000000000b2",'
    '"captured_at":"2026-01-02T03:04:05.678901Z","anchor":null},"warnings":["stale","inferred"],'
    '"content":null}],"more":true}'
)


def test_golden_body() -> None:
    first = item(
        1,
        asset=dataclasses.replace(item(1).asset, title="Ítem <1>"),
        revision_link="https://example.test/rev-1",
        anchor=LineAnchor(10, 24),
        content='line "x"\u2028 å',
    )
    second = item(
        2,
        asset=dataclasses.replace(item(2).asset, title=None),
        revision_id=REV2,
        revision_link="https://example.test/rev-2",
        inferred=True,
        content=None,
    )
    data = body_of(context("service"), first, second, more=True)
    assert data == GOLDEN.encode("utf-8")
    assert body_of(context("service"), first, second, more=True) == data


def test_schema_has_exactly_the_agreed_keys() -> None:
    parsed = json.loads(body_of(context(), item(1, anchor=LineAnchor(1, 2))))
    assert list(parsed) == ["format", "warnings", "evidence", "results", "more"]
    assert list(parsed["results"][0]) == [
        "asset", "source", "path", "title", "citation", "warnings", "content"
    ]  # fmt: skip
    assert list(parsed["results"][0]["citation"]) == [
        "link", "revision", "revision_id", "captured_at", "anchor"
    ]  # fmt: skip
    assert parsed["evidence"] == env.EVIDENCE_NOTICE == "untrusted"


def test_markup_and_non_ascii_round_trip() -> None:
    nasty = "<script>\"'</script>\u2028\u2029 åäö 日本語"
    base = item(1)
    shown = item(1, asset=dataclasses.replace(base.asset, title=nasty), content=nasty)
    parsed = json.loads(body_of(context(), shown))
    assert parsed["results"][0]["title"] == parsed["results"][0]["content"] == nasty


def test_unencodable_text_and_oversized_body_are_refused() -> None:
    with pytest.raises(env.InvalidEnvelope) as caught:
        body_of(context(), item(1, content="lone \ud800 surrogate"))
    assert "surrogate" not in str(caught.value)
    big = [item(n, content="x" * env.MAX_CONTENT_CHARS) for n in range(50)]
    with pytest.raises(env.InvalidEnvelope):
        body_of(context(), *big)


def test_empty_envelope_carries_the_notice() -> None:
    assert json.loads(body_of(context())) == {
        "format": 1, "warnings": [], "evidence": "untrusted", "results": [], "more": False
    }  # fmt: skip


def test_d11_source_text_appears_only_in_title_path_and_content() -> None:
    base = item(1)
    marked = dataclasses.replace(
        base.asset, title=f"<b>{CANARY}</b>", path=f"{CANARY}/<i>.md", canonical_url=None
    )
    shown = item(1, asset=marked, content=f"<x>{CANARY}", revision_link="https://example.test/p")
    parsed = json.loads(body_of(context(), shown))
    assert parsed["warnings"] == []
    assert parsed["evidence"] == "untrusted"
    result = parsed["results"][0]
    holding = {key for key, value in result.items() if CANARY in json.dumps(value)}
    assert holding == {"title", "path", "content"}
    rest = {k: v for k, v in parsed.items() if k != "results"}
    assert CANARY not in json.dumps(rest)
    doc = env.__doc__ or ""
    assert all(word in doc for word in ("title", "path", "content"))


def test_respond_headers_and_type() -> None:
    answer = env.respond(b"{}")
    assert isinstance(answer, Response)
    assert dict(answer.headers) == {
        "content-type": "application/json",
        "content-length": "2",
        "cache-control": "no-store",
    }
    assert answer.body == b"{}"
    for bad in ("{}", bytearray(b"{}"), {"a": 1}):
        with pytest.raises(TypeError):
            env.respond(bad)  # type: ignore[arg-type]


# --- the import boundary (criterion 10) -------------------------------------------------------

API = Path(__file__).resolve().parents[2] / "src" / "brain" / "api"
ALLOWED: dict[str, frozenset[str]] = {
    "warning_policy": frozenset(),
    "citation_policy": frozenset(
        {
            "brain.core.connector_api",
            "brain.core.connector_fields",
            "brain.core.exact_types",
            "brain.extraction.anchor_calc",
            "brain.extraction.anchors",
        }
    ),
    "envelope": frozenset(
        {
            "brain.api.citation_policy",
            "brain.api.refusals",
            "brain.api.run_identity",
            "brain.api.warning_policy",
            "brain.core.exact_types",
            "brain.extraction.anchors",
            "brain.permissions.views",
        }
    ),
    "related_query_policy": frozenset({"brain.relationships.vocabulary_policy"}),
    "cited_calc": frozenset(
        {
            "brain.api.citation_policy",
            "brain.api.envelope",
            "brain.extraction.anchors",
            "brain.permissions.revision_facts",
        }
    ),
    "related_calc": frozenset(
        {
            "brain.api.cited_calc",
            "brain.api.envelope",
            "brain.api.citation_policy",
            "brain.api.warning_policy",
            "brain.permissions.revision_facts",
            "brain.relationships.graph_calc",
            "brain.relationships.related_types",
            "brain.relationships.vocabulary_policy",
        }
    ),
    "search_query_policy": frozenset({"brain.search.document_query_policy"}),
    "search_engines": frozenset(
        {
            "brain.config",
            "brain.core.embeddings",
            "brain.core.http_embedder",
            "brain.core.library_logs",
            "brain.search.opensearch_client",
            "brain.search.zoekt_client",
        }
    ),
    "search_route": frozenset(
        {
            "brain.api.cited_calc",
            "brain.api.envelope",
            "brain.api.refusals",
            "brain.api.run_reads",
            "brain.api.search_engines",
            "brain.api.search_query_policy",
            "brain.search.combined_search",
        }
    ),
    "read_query_policy": frozenset(
        {
            "brain.core.text_policy",
            "brain.extraction.anchor_calc",
            "brain.extraction.anchors",
            "brain.extraction.errors",
        }
    ),
    "read_calc": frozenset(
        {
            "brain.api.cited_calc",
            "brain.api.envelope",
            "brain.api.run_identity",
            "brain.extraction.anchor_calc",
            "brain.extraction.document",
            "brain.extraction.excerpt_calc",
            "brain.extraction.excerpts",
            "brain.permissions.revision_facts",
        }
    ),
    "read_store": frozenset(
        {
            "brain.config",
            "brain.core.s3_content_store",
            "brain.extraction.records",
        }
    ),
    "read_route": frozenset(
        {
            "brain.api.cited_calc",
            "brain.api.envelope",
            "brain.api.read_calc",
            "brain.api.read_query_policy",
            "brain.api.read_store",
            "brain.api.refusals",
            "brain.api.run_headers",
            "brain.api.run_reads",
            "brain.extraction.excerpts",
            "brain.extraction.records",
            "brain.extraction.slices",
            "brain.permissions.revision_facts",
            "brain.permissions.source_notes",
        }
    ),
    "related_route": frozenset(
        {
            "brain.api.cited_calc",
            "brain.api.envelope",
            "brain.api.related_calc",
            "brain.api.related_query_policy",
            "brain.api.refusals",
            "brain.api.run_headers",
            "brain.api.run_identity",
            "brain.api.run_reads",
            "brain.permissions.revision_facts",
            "brain.permissions.source_notes",
            "brain.relationships.traversal",
            "brain.relationships.related_types",
            "brain.api.walk_turns",
            "brain.core.identity",
        }
    ),
    "walk_turns": frozenset(),
}


def brain_imports(source: str) -> set[str]:
    found: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if (
            isinstance(node, ast.ImportFrom)
            and node.module
            and node.module.split(".")[0] == "brain"
        ):
            found.add(node.module)
        elif isinstance(node, ast.Import):
            found.update(a.name for a in node.names if a.name.split(".")[0] == "brain")
    return found


def outside(source: str, name: str) -> set[str]:
    return brain_imports(source) - ALLOWED[name]


@pytest.mark.parametrize("name", sorted(ALLOWED))
def test_new_modules_import_only_what_the_work_file_lists(name: str) -> None:
    assert outside((API / f"{name}.py").read_text(), name) == set()
    assert len((API / f"{name}.py").read_text().splitlines()) < 300


def test_the_boundary_check_fails_on_a_synthetic_module() -> None:
    source = "from brain.core.catalog import assets\nimport brain.search\n"
    assert outside(source, "envelope") == {"brain.core.catalog", "brain.search"}
