"""``LocalRoots`` on ``Source`` and in the connector contract (M04-16 criterion 3, decisions 3, 4).

Synthetic paths only; nothing here touches the filesystem.
"""

from __future__ import annotations

import copy
import logging
import pickle
from dataclasses import replace
from typing import Any
from uuid import uuid4

import pytest

from brain.core import connector_api, local_roots
from brain.core.connector_api import (
    ConnectorError,
    InvalidValue,
    LocalRootRefused,
    LocalRoots,
    Source,
    no_local_roots,
)
from brain.core.secret_refs import no_secrets
from brain.testing.fake_connector import make_source
from brain.testing.local_roots import local_roots_for

CANARY = "/srv/LEAK-CANARY-PATH"
ROOT = "/srv/share"


def source_with(view: Any = None, **kwargs: Any) -> Source:
    if view is None:
        return Source(uuid4(), "fake", {}, no_secrets(), **kwargs)
    return Source(uuid4(), "fake", {}, no_secrets(), local_roots=view, **kwargs)


# --- the contract module --------------------------------------------------------------------


def test_connector_api_re_exports_the_view_the_error_and_the_default() -> None:
    for name in ("LocalRoots", "LocalRootRefused", "no_local_roots"):
        assert name in connector_api.__all__
    assert connector_api.LocalRoots is local_roots.LocalRoots
    assert connector_api.no_local_roots is local_roots.no_local_roots
    assert issubclass(LocalRootRefused, ConnectorError)


def test_connector_api_does_not_re_export_the_constructor_helpers() -> None:
    for name in ("allowed_local_roots", "for_source", "local_roots_for", "local_roots"):
        assert name not in connector_api.__all__
        assert not hasattr(connector_api, name), name


# --- the default allows nothing ---------------------------------------------------------------


@pytest.mark.parametrize("path", [ROOT, "/", "/a", "/srv/share/a", CANARY])
def test_a_source_without_local_roots_allows_nothing(path: str) -> None:
    source = source_with()
    assert source.local_roots.allows(path) is False
    with pytest.raises(LocalRootRefused):
        source.local_roots.check(path)


def test_the_default_is_bound_to_the_source() -> None:
    source = source_with()
    assert type(source.local_roots) is LocalRoots
    assert source.local_roots.source_id == source.id


def test_make_source_without_local_roots_allows_nothing() -> None:
    assert make_source().local_roots.allows(ROOT) is False


def test_no_local_roots_allows_nothing() -> None:
    assert no_local_roots().allows(ROOT) is False


# --- construction and exact type -------------------------------------------------------------


def test_the_testing_helper_allows_its_paths_on_a_source() -> None:
    source = source_with(local_roots_for(ROOT, "/data/x"))
    assert source.local_roots.allows(ROOT + "/a")
    assert source.local_roots.allows("/data/x")
    assert not source.local_roots.allows("/data")
    source.local_roots.check(ROOT + "/a")  # returns: allowed
    assert source.local_roots.source_id == source.id


def test_make_source_carries_given_local_roots() -> None:
    source = make_source(local_roots=local_roots_for(ROOT))
    assert source.local_roots.allows(ROOT)


def test_a_bound_view_is_kept_by_replace() -> None:
    source = source_with(local_roots_for(ROOT))
    view = source.local_roots
    assert replace(source, config={"a": 1}).local_roots is view


class SubRoots(LocalRoots):
    __slots__ = ()

    def allows(self, path: object) -> bool:
        return True


class DuckRoots:
    source_id = None

    def allows(self, path: object) -> bool:
        return True

    def check(self, path: object) -> None:
        return None


@pytest.mark.parametrize("view", [SubRoots([ROOT]), DuckRoots(), [ROOT], ROOT], ids=repr)
def test_a_source_refuses_a_view_that_is_not_exactly_the_core_s(view: Any) -> None:
    with pytest.raises(InvalidValue):
        source_with(view)


def test_a_source_refuses_a_view_built_for_another_source() -> None:
    with pytest.raises(InvalidValue):
        source_with(local_roots_for(ROOT, source_id=uuid4()))


def test_a_view_built_for_the_source_is_kept() -> None:
    source_id = uuid4()
    view = local_roots_for(ROOT, source_id=source_id)
    source = Source(source_id, "fake", {}, no_secrets(), local_roots=view)
    assert source.local_roots is view


@pytest.mark.parametrize(
    "roots",
    [
        [CANARY + "/"],
        [CANARY + "/../x"],
        ["relative" + CANARY],
        ["/"],
        [CANARY + "\x00"],
        [1],
        ("/srv/ok", None),
    ],
    ids=repr,
)
def test_an_invalid_root_is_refused_with_fixed_text(roots: Any) -> None:
    with pytest.raises(InvalidValue) as info:
        local_roots.allowed_local_roots(roots)
    assert "CANARY" not in str(info.value)


@pytest.mark.parametrize("roots", ["/srv/share", {"/srv/share"}, None], ids=repr)
def test_roots_must_be_a_list_or_a_tuple(roots: Any) -> None:
    with pytest.raises(InvalidValue):
        LocalRoots(roots)


def test_at_most_sixty_four_roots() -> None:
    assert LocalRoots([f"/r{n}" for n in range(64)]).allows("/r63/a")
    with pytest.raises(InvalidValue):
        LocalRoots([f"/r{n}" for n in range(65)])


def test_a_source_id_must_be_a_uuid() -> None:
    with pytest.raises(InvalidValue):
        LocalRoots([ROOT], "not-a-uuid")  # type: ignore[arg-type]


def test_the_view_is_read_only() -> None:
    view = local_roots_for(ROOT)
    with pytest.raises(AttributeError):
        view._roots = ("/",)
    with pytest.raises(AttributeError):
        view.allows = lambda path: True  # type: ignore[method-assign]
    with pytest.raises(AttributeError):
        del view._roots
    assert not view.allows("/etc")


def test_a_copied_view_allows_the_same() -> None:
    view = local_roots_for(ROOT)
    assert copy.copy(view).allows(ROOT)
    assert not copy.deepcopy(view).allows("/etc")


# --- no path in repr, str or the error -------------------------------------------------------


def test_repr_and_str_show_the_count_only() -> None:
    view = local_roots_for(CANARY, "/srv/other")
    assert repr(view) == "<LocalRoots 2 roots>"
    assert str(view) == repr(view)
    source = source_with(view)
    for shown in (repr(source), str(source), repr(source.local_roots)):
        assert "CANARY" not in shown
        assert "/srv" not in shown


def test_the_refusal_text_is_fixed_and_holds_no_path() -> None:
    view = local_roots_for("/srv/LEAK-CANARY-ROOT")
    with pytest.raises(LocalRootRefused) as info:
        view.check(CANARY + "/x")
    text = str(info.value)
    assert text == "the local path is not under an allowed local root"
    assert "CANARY" not in text
    assert "CANARY" not in repr(info.value)
    assert info.value.args == (text,)
    assert info.value.__cause__ is None
    assert info.value.__context__ is None


def test_the_refusal_survives_pickling_with_its_text() -> None:
    error = pickle.loads(pickle.dumps(LocalRootRefused()))
    assert type(error) is LocalRootRefused
    assert str(error) == "the local path is not under an allowed local root"


# --- the log line ------------------------------------------------------------------------------


def _refusal_records(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.getMessage() == "local root refused"]


def test_a_refusal_is_logged_once_per_view_with_the_source_id_and_no_path(
    caplog: pytest.LogCaptureFixture,
) -> None:
    source = source_with(local_roots_for("/srv/LEAK-CANARY-ROOT"))
    caplog.set_level(logging.WARNING, logger="brain.core.local_roots")
    for path in (CANARY, CANARY + "/a", "relative-CANARY"):
        with pytest.raises(LocalRootRefused):
            source.local_roots.check(path)
    source.local_roots.check("/srv/LEAK-CANARY-ROOT/a")  # allowed: no log line
    records = _refusal_records(caplog)
    assert len(records) == 1
    assert records[0].fields == {"source_id": str(source.id)}  # type: ignore[attr-defined]
    assert "CANARY" not in caplog.text
    assert all("CANARY" not in str(r.__dict__) for r in caplog.records)


def test_allows_alone_does_not_log(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.WARNING, logger="brain.core.local_roots")
    assert not source_with().local_roots.allows(CANARY)
    assert _refusal_records(caplog) == []
