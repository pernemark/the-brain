"""The kit's rules for the name of an item (``docs/work/M12-117.md`` criterion 6):
``too-large-seen`` and ``ref-names``. The fake passes; each broken one fails by the rule it breaks.
Synthetic data only."""

from __future__ import annotations

import dataclasses
from collections.abc import Callable
from typing import Any

import pytest

from brain.core.connector_api import (
    Discovery,
    FetchedItem,
    ItemRef,
    SeenItem,
    Source,
)
from brain.testing.connector_contract import ContractFailure, Scenario, Step, run_contract
from brain.testing.fake_backend import FakeItem, revision_of
from brain.testing.fake_connector import (
    FakeBackend,
    FakeConnector,
    FakeConnectorWithoutStillGives,
)
from brain.testing.fake_scenario import standard_scenario

pytestmark = pytest.mark.anyio

Then = Callable[[FakeBackend], Step]


async def run(
    cls: type[FakeConnectorWithoutStillGives] = FakeConnector,
    then: tuple[Then, ...] = (),
    *,
    unread: frozenset[str] = frozenset(),
    scenario: dict[str, Any] | None = None,
    prepare: Callable[[FakeBackend], None] | None = None,
    **kwargs: Any,
) -> Any:
    """The standard scenario, with ``then`` after its steps; item ``z`` is over the limit."""
    backend = FakeBackend()
    if prepare is not None:
        prepare(backend)
    base = standard_scenario(backend)
    steps = [*base.steps, *(make(backend) for make in then)]
    steps = [dataclasses.replace(s, too_large_unread=unread) for s in steps]
    given = dataclasses.replace(base, steps=steps, **(scenario or {}))
    return await run_contract(lambda: cls(backend, page_size=2, **kwargs), given)


async def fails(rule: str, match: str, *args: Any, **kwargs: Any) -> None:
    with pytest.raises(ContractFailure) as info:
        await run(*args, **kwargs)
    assert (info.value.rule, match in str(info.value)) == (rule, True), str(info.value)


def also(name: str, apply: Callable[[FakeBackend], object], **stated: Any) -> Then:
    """A step after the scenario's own, which keeps what its last step says of the items."""

    def make(backend: FakeBackend) -> Step:
        last = standard_scenario(FakeBackend()).steps[-1]
        return dataclasses.replace(
            last, name=name, apply=lambda: apply(backend), expect={}, principals={}, **stated
        )

    return make


def retitle(external_id: str, title: str, *, listed: bool = True) -> Then:
    return also(
        f"retitle {external_id}",
        lambda backend: backend.retitle(external_id, title),
        retitled=frozenset({external_id}) if listed else frozenset(),
    )


def silent(name: SeenItem, _: ItemRef) -> None:
    return None


def of_the_ref(name: SeenItem, ref: ItemRef) -> SeenItem:
    return dataclasses.replace(name, path=str(ref.path), source_revision=str(ref.source_revision))


def altered(**changed: str) -> Callable[[SeenItem, ItemRef], SeenItem]:
    return lambda name, _: dataclasses.replace(name, **changed)


# --- too-large-seen ------------------------------------------------------------------------------


@pytest.mark.parametrize("cls", [FakeConnector, FakeConnectorWithoutStillGives])
async def test_the_fake_says_the_name_and_passes(
    cls: type[FakeConnectorWithoutStillGives],
) -> None:
    assert (await run(cls)).too_large >= 1


async def test_without_the_call_the_name_must_be_said() -> None:
    await fails("too-large-seen", "without its name", FakeConnectorWithoutStillGives, tell=silent)


async def test_with_the_call_it_may_be_left_out() -> None:
    await run(FakeConnector, tell=silent)


async def test_an_id_refused_before_its_metadata_may_leave_it_out() -> None:
    await run(FakeConnectorWithoutStillGives, unread=frozenset({"z"}), tell=silent)


@pytest.mark.parametrize("cls", [FakeConnector, FakeConnectorWithoutStillGives])
async def test_the_path_of_the_ref_is_not_the_name(
    cls: type[FakeConnectorWithoutStillGives],
) -> None:
    await fails("too-large-seen", "another path", cls, tell=of_the_ref)


@pytest.mark.parametrize(
    ("changed", "field"),
    [
        ({"external_id": "y"}, "external id"),
        ({"path": "elsewhere"}, "path"),
        ({"source_revision": "older"}, "revision"),
        ({"title": "another"}, "title"),
        ({"canonical_url": "https://example.invalid/elsewhere"}, "link"),
    ],
)
async def test_what_is_said_must_be_right(changed: dict[str, str], field: str) -> None:
    # The link is held to the one a listing gave, the title to the one a change gave.
    await fails(
        "too-large-seen",
        f"another {field}",
        then=(retitle("z", "z.bin"),),
        prepare=lambda b: setattr(b, "lists_links", True),
        tell=altered(**changed),
    )


async def test_the_title_of_the_step_before_is_not_the_name() -> None:
    first: dict[str, str] = {}

    def remembered(name: SeenItem, _: ItemRef) -> SeenItem:
        return dataclasses.replace(name, title=first.setdefault(name.external_id, name.title))

    await fails(
        "too-large-seen",
        "another title",
        FakeConnectorWithoutStillGives,
        (retitle("z", "a newer title"),),
        tell=remembered,
    )


@pytest.mark.parametrize(
    "value",
    [("z",), SeenItem("z", "p", "r", None, "l")],  # type: ignore[arg-type]
)
async def test_what_is_said_has_the_contracts_types(value: Any) -> None:
    await fails("value-type", "name of", tell=lambda name, ref: value)


# --- ref-names -----------------------------------------------------------------------------------


async def test_a_retitle_with_a_new_revision_passes() -> None:
    await run(then=(retitle("a", "a newer title"), retitle("z", "another title")))


async def test_a_listed_retitle_that_did_not_happen_fails() -> None:
    step = also("nothing", lambda backend: None, retitled=frozenset({"a"}))
    await fails("ref-names", "has not another title", then=(retitle("a", "x"), step))


async def test_a_title_changed_without_a_new_revision(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(FakeItem, "revision", property(lambda item: revision_of(item.content)))
    await fails("ref-names", "two titles", then=(retitle("a", "a newer title"),))
    # A connector without the call has no such rule: its refs answer for nothing.
    await run(FakeConnectorWithoutStillGives, (retitle("a", "a newer title"),))


@pytest.mark.parametrize(
    "link", ["https://example.invalid/elsewhere/a", "https://other.example.invalid/items/a"]
)
async def test_a_link_changed_alone(link: str) -> None:
    moved = also("the link moves", lambda backend: backend.links.update(a=link))
    await fails("ref-names", "two links", then=(moved,))


class OtherTitle(FakeConnector):
    async def fetch(self, source: Source, item_ref: ItemRef) -> FetchedItem:
        return dataclasses.replace(await super().fetch(source, item_ref), title="fetched title")


class OtherLink(FakeConnector):
    async def discover(self, source: Source) -> Discovery:
        found = await super().discover(source)
        items = [
            dataclasses.replace(i, canonical_url=f"https://example.invalid/listed/{n}")
            for n, i in enumerate(found.items)
        ]
        return dataclasses.replace(found, items=items)


async def test_one_title_in_a_change_and_another_in_fetch() -> None:
    await fails("ref-names", "two titles", OtherTitle, (retitle("a", "a newer title"),))


async def test_one_link_in_the_listing_and_another_in_fetch() -> None:
    await fails("ref-names", "two links", OtherLink)


async def test_a_source_with_titles_of_its_own_needs_a_retitle_step() -> None:
    def titled(backend: FakeBackend) -> None:
        backend.add("t", "docs/t.md", b"tango", principals=["public"])
        backend.retitle("t", "A title that is not the path's")

    await fails("ref-names", "no step of the scenario changes a title alone", prepare=titled)
    await run(prepare=titled, then=(retitle("a", "a newer title"),))
    await run(FakeConnectorWithoutStillGives, prepare=titled)


async def test_the_part_taken_as_a_version_may_not_hold_the_title() -> None:
    def named(backend: FakeBackend) -> None:
        backend.links["a"] = "https://example.invalid/v/a.md"

    def last_segment_out(link: str) -> str:
        return link.rsplit("/", 1)[0]

    await fails(
        "ref-names",
        "holds the title",
        prepare=named,
        scenario={"link_without_version": last_segment_out},
    )


async def test_a_part_that_names_a_version_may_differ() -> None:
    def versioned(backend: FakeBackend) -> None:
        backend.links["a"] = "https://example.invalid/items/a?at=1"

    moved = also(
        "a newer version in the link",
        lambda backend: backend.links.update(a="https://example.invalid/items/a?at=2"),
    )
    await fails("ref-names", "two links", prepare=versioned, then=(moved,))
    await run(
        prepare=versioned,
        then=(moved,),
        scenario={"link_without_version": lambda link: link.partition("?")[0]},
    )


def test_the_new_fields_are_off_by_default() -> None:
    step, scenario = Step("s", lambda: None), standard_scenario(FakeBackend())
    assert (step.retitled, step.too_large_unread) == (frozenset(), frozenset())
    assert isinstance(scenario, Scenario)
    assert scenario.link_without_version is None
    assert scenario.title_of_path("a/b.md") == "b.md"
