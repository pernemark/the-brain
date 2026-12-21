"""A connector-chosen reason for a ``skipped`` listing never stops a reconcile (M02-6, Architect
review of PR #134, finding 1).

``discover`` may report an item ``skipped`` with any non-blank text as its reason. With a source
revision the reason is checked by ``RevisionInput`` (``InvalidInput``, a per-item failure record);
without one it first reaches the coverage rules, which must not turn it into a whole-batch error.
Both cases are checked with the one shared rule ``coverage_policy.reason_ok``. Real PostgreSQL, the
fake connector. Synthetic data only.

In a sync the reason of every observation is the engine's own code (``max_item_bytes``, ``denied``,
``contract_violation`` or a class name cut to 100 characters), so no connector text reaches it.
"""

from __future__ import annotations

import pytest

from brain.core import coverage_policy
from brain.core.catalog import revisions
from brain.core.catalog.errors import InvalidInput
from brain.core.catalog.revisions import RevisionInput
from tests.core.coverage_support import check, states
from tests.core.engine_support import Rig

pytestmark = pytest.mark.anyio

BAD_REASONS = {
    "long": "r" * 201,
    "nul": "a\x00b",
    "surrogate": "a\ud800b",
}  # a blank one is refused by DiscoveredItem


@pytest.mark.parametrize("reason", ["r" * 200, "a b", "x"])
def test_the_one_rule_accepts_a_reason_within_the_limits(reason: str) -> None:
    assert coverage_policy.reason_ok(reason)


@pytest.mark.parametrize("reason", [*BAD_REASONS.values(), "", "   ", None, b"x", 3])
def test_the_one_rule_refuses_the_rest_and_revision_input_applies_the_same_rule(
    reason: object,
) -> None:
    assert not coverage_policy.reason_ok(reason)
    with pytest.raises(InvalidInput):
        RevisionInput("r1", "skipped", reason=reason)  # type: ignore[arg-type]


def test_revision_input_uses_the_shared_predicate_not_a_copy() -> None:
    """Mutation: give ``revisions`` its own copy of the rule (this fails if it defines one)."""
    assert not hasattr(revisions, "_reason_ok")
    assert not hasattr(revisions, "MAX_REASON_CHARS")


@pytest.mark.parametrize("with_revision", [False, True])
async def test_a_bad_skip_reason_fails_its_item_and_the_reconcile_completes(
    rig: Rig, with_revision: bool
) -> None:
    """Mutation: drop the reason check before ``apply_change`` in ``reconcile_write._apply`` (the
    no-revision case then raises ``InvalidTransition`` and the whole run fails)."""
    rig.add("good", b"fine")
    rig.add("gone", b"later removed")
    await rig.sync()
    assert await states(rig) == {"good": ("indexed", None), "gone": ("indexed", None)}
    rig.backend.delete("gone")  # only the reconcile notices: a missing-item deletion (D13)
    for name, reason in BAD_REASONS.items():
        rig.add(f"bad-{name}", b"x")
        rig.backend.skipped[f"bad-{name}"] = reason
        if not with_revision:
            rig.connector.without_revision.add(f"bad-{name}")
    rig.add("fine-skip", b"y")
    rig.backend.skipped["fine-skip"] = "unsupported_type"
    rig.connector.without_revision.add("fine-skip")
    await rig.reconcile()
    kind, status, _ = (await rig.runs())[-1]
    assert (kind, status) == ("reconcile", "succeeded")
    found = await states(rig)
    # M02-15: NUL and a lone surrogate fail the one text predicate at the guard (a refused entry,
    # contract_violation); a reason over 200 characters passes it and fails RevisionInput.
    expected = {
        "long": "InvalidInput",
        "nul": "contract_violation",
        "surrogate": "contract_violation",
    }
    for name in BAD_REASONS:
        assert found[f"bad-{name}"] == ("failed", expected[name]), name
    assert found["good"] == ("indexed", None)
    assert found["fine-skip"] == ("skipped", "unsupported_type")
    assert "gone" not in found  # the missing-item deletion of the same run still ran
    counts = await check(rig)
    assert counts["failed"] == len(BAD_REASONS)
    assert counts["indexed"] == 1
    assert counts["skipped"] == 1
