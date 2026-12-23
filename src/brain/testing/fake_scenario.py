"""The standard scenario for :class:`~brain.testing.fake_connector.FakeConnector`.

It scripts everything criterion 8 of M02-2 names: adds in two collections, a change, a rename, a
permission change and a revocation of ``public``, a deletion and the re-creation of the deleted
item, denied, failing and unknown-permission items, a skipped item, evidence that turns unknown
after being known, a burst of changes across pages, and a delete and re-add within one step.
M02-12 adds an item over the source's ``max_item_bytes``, whose ``fetch`` must raise
``ItemTooLarge`` (``too_large``), and a final step that leaves an item deleted, so the last
``discover`` pass checks ``discover-live`` and the item's ``deleted-not-present``.
M12-20 adds the pair of calls that turns a rate limit of the whole source on and off.
Synthetic data only.
"""

from __future__ import annotations

from brain.core.connector_api import Source
from brain.testing.connector_contract import Scenario, Step
from brain.testing.connector_contract_limit import LimitSwitch
from brain.testing.fake_connector import FakeBackend, make_source

READERS = "fake:group/readers"
EDITORS = "fake:group/editors"
ADMINS = "fake:group/admins"
USER = "fake:user/u-1"


def standard_scenario(backend: FakeBackend, source: Source | None = None) -> Scenario:
    source = source or make_source()
    oversized = bytes(source.limits.max_item_bytes + 1)  # one byte over the source's limit

    def initial() -> None:
        backend.collection("c1", "Docs")
        backend.collection("c2", "Wiki")
        backend.add("a", "docs/a.md", b"alpha 1", principals=[READERS], collection="c1")
        backend.add("b", "wiki/b.md", b"bravo 1", principals=["public"], collection="c2")
        backend.add("d", "docs/d.md", b"delta 1", principals=[USER, EDITORS], collection="c1")
        backend.add("s", "docs/s.bin", b"skipped", principals=[READERS], collection="c1")
        backend.skipped["s"] = "media type not indexed"

    def unscripted() -> None:
        backend.add("e", "docs/e.md", b"echo", principals=[READERS])
        backend.add("f", "docs/f.md", b"foxtrot", principals=[READERS])
        backend.add("g", "docs/g.md", b"golf", principals=[READERS])
        backend.denied.add("e")
        backend.failing.add("f")
        backend.unknown.add("g")

    def burst() -> None:
        for n in range(5):
            backend.add(f"h{n}", f"burst/h{n}.md", f"hotel {n}".encode(), principals=[EDITORS])

    def revoke() -> None:
        backend.set_permissions("a", [ADMINS])
        backend.set_permissions("b", [READERS])

    def delete_and_readd() -> None:
        backend.delete("h0")
        backend.add("h0", "burst/h0.md", b"hotel 0 again", principals=[EDITORS])

    denied = frozenset({"e"})
    failing = frozenset({"f"})
    too_large = frozenset({"z"})
    steps = [
        Step(
            "initial adds",
            initial,
            expect={"a": "added", "b": "added", "d": "added", "s": "added"},
            principals={"a": frozenset({READERS}), "b": frozenset({"public"})},
        ),
        Step("change", lambda: backend.change("a", b"alpha 2"), expect={"a": "changed"}),
        Step("rename", lambda: backend.rename("b", "wiki/b-renamed.md"), expect={"b": "renamed"}),
        Step(
            "permission change and revocation of public",
            revoke,
            principals={"a": frozenset({ADMINS}), "b": frozenset({READERS})},
        ),
        Step("delete", lambda: backend.delete("d"), expect={"d": "deleted"}),
        Step(
            "re-create after deletion",
            lambda: backend.add("d", "docs/d.md", b"delta 2", principals=[EDITORS]),
            expect={"d": "added"},
            principals={"d": frozenset({EDITORS})},
        ),
        Step(
            "denied, failing and unknown items",
            unscripted,
            expect={"e": "added", "f": "added", "g": "added"},
            principals={"f": frozenset({READERS})},
            unknown=frozenset({"g"}),
            denied=denied,
            failing=failing,
        ),
        Step(
            "known evidence turns unknown",
            lambda: backend.unknown.add("a"),
            unknown=frozenset({"a", "g"}),
            denied=denied,
            failing=failing,
        ),
        Step(
            "a burst across pages",
            burst,
            expect={f"h{n}": "added" for n in range(5)},
            denied=denied,
            failing=failing,
        ),
        Step(
            "delete and re-add in one step",
            delete_and_readd,
            expect={"h0": "added"},
            denied=denied,
            failing=failing,
        ),
        Step(
            "an item over the size limit",
            lambda: backend.add("z", "big/z.bin", oversized, principals=[READERS]),
            expect={"z": "added"},
            denied=denied,
            failing=failing,
            too_large=too_large,
        ),
        Step(
            "left deleted",
            lambda: backend.delete("h1"),
            expect={"h1": "deleted"},
            denied=denied,
            failing=failing,
            too_large=too_large,
        ),
    ]
    limit = LimitSwitch(lambda: backend.limit(60), backend.unlimit)
    return Scenario(source, steps, rate_limit=limit)
