"""``brain.core.job_registry``: registrations and the immutable registry (M04-11 criteria 1, 2).

No I/O. Synthetic kinds only.
"""

from __future__ import annotations

import dataclasses
from typing import Any

import pytest

from brain.core import job_registry
from brain.core.job_registry import AFTER_RUN, InvalidRegistration, JobHandler
from brain.core.job_types import Job


async def noop(job: Job) -> None:
    return None


async def other(job: Job) -> None:
    return None


class KindStr(str):
    pass


def entry(kind: str, after: str | None = None) -> JobHandler:
    return JobHandler(kind, noop, after)


def test_a_valid_entry_of_each_after_form() -> None:
    assert entry("extract", AFTER_RUN).after == "run"
    assert entry("index", "extract").after == "extract"
    assert entry("reindex").after is None
    assert JobHandler("a" + "b" * 62, noop).kind == "a" + "b" * 62  # 63 characters
    assert entry("a_1").kind == "a_1"


@pytest.mark.parametrize(
    "kind",
    ["Sync", "sync", "reconcile", "run", "", "a-b", "é", "a" * 64, "1a", "_a", KindStr("extract")],
)
def test_a_bad_kind_is_refused(kind: str) -> None:
    with pytest.raises(InvalidRegistration):
        JobHandler(kind, noop)


def test_none_and_non_str_kinds_are_refused() -> None:
    for kind in (None, 3, b"extract"):
        with pytest.raises(InvalidRegistration):
            JobHandler(kind, noop)  # type: ignore[arg-type]


def test_a_non_callable_handler_is_refused() -> None:
    with pytest.raises(InvalidRegistration):
        JobHandler("extract", "not callable")  # type: ignore[arg-type]


@pytest.mark.parametrize("after", ["", "Run", "a-b", KindStr("run"), 3])
def test_a_bad_after_is_refused(after: Any) -> None:
    with pytest.raises(InvalidRegistration):
        JobHandler("extract", noop, after)


def test_the_error_is_a_value_error_with_fixed_text() -> None:
    with pytest.raises(ValueError, match="valid pipeline kind") as caught:
        JobHandler("sync\nSECRET-CANARY", noop)
    assert "SECRET-CANARY" not in str(caught.value)


def test_the_entry_is_an_exact_frozen_slotted_dataclass() -> None:
    item = entry("extract")
    assert dataclasses.is_dataclass(item)
    with pytest.raises(dataclasses.FrozenInstanceError):
        item.kind = "other"  # type: ignore[misc]
    assert not hasattr(item, "__dict__")


def test_reserved_kinds_are_the_core_kinds_and_run() -> None:
    assert job_registry.RESERVED == ("sync", "reconcile", "run")
    assert job_registry.KIND_PATTERN == r"[a-z][a-z0-9_]{0,62}"
    assert job_registry.AFTER_RUN == "run"


def test_two_pipeline_kinds_after_run_and_one_after_the_first() -> None:
    registry = job_registry.build(
        {"sync": noop, "reconcile": noop},
        [entry("zeta", AFTER_RUN), entry("extract", AFTER_RUN), entry("index", "extract")],
    )
    assert sorted(registry.handlers) == ["extract", "index", "reconcile", "sync", "zeta"]
    assert registry.after_run == ("extract", "zeta")
    assert registry.followers("extract") == ("index",)
    assert registry.followers("index") == ()
    assert registry.followers("sync") == ()
    assert registry.followers("unknown") == ()


def test_followers_are_sorted() -> None:
    registry = job_registry.build(
        {}, [entry("a", AFTER_RUN), entry("c", "a"), entry("b", "a"), entry("d", None)]
    )
    assert registry.followers("a") == ("b", "c")
    assert registry.after_run == ("a",)


def test_the_registry_maps_each_kind_to_its_handler_read_only() -> None:
    registry = job_registry.build({"sync": noop}, [JobHandler("extract", other, AFTER_RUN)])
    assert registry.handlers["extract"] is other
    assert registry.handlers["sync"] is noop
    with pytest.raises(TypeError):
        registry.handlers["x"] = noop  # type: ignore[index]
    with pytest.raises(dataclasses.FrozenInstanceError):
        registry.after_run = ()  # type: ignore[misc]


def test_a_kind_registered_twice_is_refused_not_overridden() -> None:
    with pytest.raises(InvalidRegistration):
        job_registry.build({}, [JobHandler("extract", noop), JobHandler("extract", other)])


def test_a_kind_that_is_also_a_core_kind_is_refused() -> None:
    with pytest.raises(InvalidRegistration):
        job_registry.build({"extract": noop}, [entry("extract")])


@pytest.mark.parametrize("core", [{"sync": noop}, {"sync": noop, "reconcile": noop}])
def test_an_after_that_names_a_core_kind_is_refused(core: dict[str, Any]) -> None:
    with pytest.raises(InvalidRegistration):
        job_registry.build(core, [entry("extract", "sync")])
    with pytest.raises(InvalidRegistration):
        job_registry.build(core, [entry("extract", "reconcile")])


def test_an_after_that_names_no_registered_kind_is_refused() -> None:
    with pytest.raises(InvalidRegistration):
        job_registry.build({}, [entry("index", "extract")])


def test_a_kind_cannot_follow_itself() -> None:
    with pytest.raises(InvalidRegistration):
        job_registry.build({}, [entry("extract", "extract")])


def test_a_cycle_of_three_is_refused() -> None:
    cycle = [entry("a", "c"), entry("b", "a"), entry("c", "b")]
    with pytest.raises(InvalidRegistration):
        job_registry.build({}, cycle)


def test_a_chain_that_ends_at_run_is_not_a_cycle() -> None:
    chain = [entry("a", AFTER_RUN), entry("b", "a"), entry("c", "b")]
    assert job_registry.build({}, chain).followers("b") == ("c",)


def test_a_cycle_that_does_not_include_the_first_kind_is_refused() -> None:
    with pytest.raises(InvalidRegistration):
        job_registry.build({}, [entry("a", "b"), entry("b", "c"), entry("c", "b")])


def test_a_non_registration_is_refused() -> None:
    with pytest.raises(InvalidRegistration):
        job_registry.build({}, [("extract", noop)])  # type: ignore[list-item]


def test_changing_the_inputs_after_build_changes_nothing() -> None:
    core: dict[str, Any] = {"sync": noop}
    extra = [entry("extract", AFTER_RUN)]
    registry = job_registry.build(core, extra)
    core["reconcile"] = noop
    core["sync"] = other
    extra.append(entry("index", "extract"))
    assert sorted(registry.handlers) == ["extract", "sync"]
    assert registry.handlers["sync"] is noop
    assert registry.after_run == ("extract",)
    assert registry.followers("extract") == ()


def test_a_generator_of_registrations_is_read_once() -> None:
    registry = job_registry.build({}, (entry(f"k{i}", AFTER_RUN) for i in range(3)))
    assert registry.after_run == ("k0", "k1", "k2")
