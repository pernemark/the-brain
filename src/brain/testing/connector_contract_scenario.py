"""What a connector's run of the contract kit is given and what it reports
(``brain.testing.connector_contract``, which exports these names).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field

from brain.core.connector_api import Source
from brain.testing.connector_contract_limit import LimitSwitch

__all__ = ["ContractReport", "Scenario", "Step"]


@dataclass(frozen=True)
class Step:
    """One change to the backend and what the connector must then report.

    ``expect`` maps an external id to the kind ``changes`` must report for it. ``principals`` maps
    an external id to the exact principals its evidence must hold afterwards; ``unknown`` lists ids
    whose evidence the backend cannot establish; ``denied`` and ``failing`` list ids whose fetch
    may raise ``ItemDenied`` or ``ConnectorError``; ``too_large`` lists ids whose ``fetch`` must
    raise ``ItemTooLarge`` (a connector that knows the size from metadata raises it before reading
    the content).

    ``denied`` also covers a deleted id: where the step lists an id it reports ``deleted``, its
    ``fetch`` may raise ``ItemDenied`` instead of ``ItemGone`` (the source took the platform's
    access away). The listing counts for that step only.

    The evidence read gets a reported change's ``ref``; for an id stated but not reported, the ref
    of its last reported non-``deleted`` change; else ``ItemRef(external_id)``.

    ``too_large_unread`` names ids of ``too_large`` whose size is refused before their metadata is
    read, so there is no name to say (rule ``too-large-seen``). ``retitled`` names ids whose title
    alone this step changes at the source (rule ``ref-names``).

    For an id that is a key of ``principals`` and not in ``unknown``, ``permissions`` must return
    exactly those principals: ``PermissionUnknown`` fails (``evidence-current``). For an id in
    ``unknown``, ``PermissionUnknown`` is required (``unknown-permission``).
    """

    name: str
    apply: Callable[[], object]
    expect: Mapping[str, str] = field(default_factory=dict)
    principals: Mapping[str, frozenset[str]] = field(default_factory=dict)
    unknown: frozenset[str] = frozenset()
    denied: frozenset[str] = frozenset()
    failing: frozenset[str] = frozenset()
    too_large: frozenset[str] = frozenset()
    too_large_unread: frozenset[str] = frozenset()
    retitled: frozenset[str] = frozenset()


def _last_segment(path: str) -> str:
    return path.rsplit("/", 1)[-1]


@dataclass(frozen=True)
class Scenario:
    source: Source
    steps: Sequence[Step]
    snapshot: bool = False  # a source that sees only its present state: ``replay-present``
    rate_limit: LimitSwitch | None = None  # a source with a limit of its own: ``rate-limited``
    refused: Source | None = None  # settings the connector refuses: ``settings-refused``
    # ``still_gives`` answers from the answer that gave the permissions too: ``one-answer``
    one_answer: bool = False
    # ``ref-names``: takes out of a link the part that names a fixed version at the source
    link_without_version: Callable[[str], str] | None = None
    # ``ref-names``: the title a path gives; a source with other titles has a ``retitled`` step
    title_of_path: Callable[[str], str] = _last_segment


@dataclass(frozen=True)
class ContractReport:
    """What the run exercised, so a test can tell a vacuous pass from a real one."""

    steps: int
    changes: int
    kinds: frozenset[str]
    fetched: int
    evidence: int
    permission_unknown: int
    discovered: int
    left_deleted: int  # items whose last reported change is ``deleted`` at the end of the run
    too_large: int  # ``ItemTooLarge`` answers seen where the step lists the id in ``too_large``
    rate_limited: int = 0  # ``RateLimited`` answers: 4 with ``Scenario.rate_limit``, else 0
    together: int = 0  # answers of ``permissions_of`` compared with those of the single call
    given: int = 0  # items ``still_gives`` was required to give
    not_given: int = 0  # asks to be refused: deleted, or of before
    fetched_again: int = 0  # ``fetch-live``: changed items it checked
