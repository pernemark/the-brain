"""Input model checks of the Jira mapping (M06-5 criterion 2).

Synthetic: invented names, hosts under ``example.test``; see ``cases.py``.
"""

from __future__ import annotations

import pytest

from brain.connectors.jira import map_access
from brain.core.connector_api import PermissionUnknown
from tests.connectors.jira.cases import Ids, malformed

CASES = malformed()
# The parts of an item are checked first, before anything else could raise for them.
PARTS = {
    "comment without its issue",
    "comment kind without comment",
    "project kind with an issue",
}


def test_case_list_covers_criterion_two() -> None:
    labels = {label for label, _ in CASES}
    assert len(labels) == len(CASES)
    for needed in (
        "kind other",
        "issue without its project",
        "comment without its issue",
        "duplicate role id",
        "role actors of another project",
        "membership not lower-cased",
        "project type str subclass",
        "archived flag bool subclass",
        "naive time",
        "future time",
        "instance not str",
        "holder not Holder",
    ):
        assert needed in labels


def test_the_base_input_maps() -> None:
    result = map_access(Ids("x").base())
    assert result.evidence.principals


@pytest.mark.parametrize(("label", "value"), CASES, ids=[c[0] for c in CASES])
def test_malformed_input_is_unknown(label: str, value: object) -> None:
    with pytest.raises(PermissionUnknown) as caught:
        map_access(value)  # type: ignore[arg-type]
    assert type(caught.value) is PermissionUnknown, label
    assert caught.value.__cause__ is None
    assert caught.value.__context__ is None
    if label in PARTS:
        assert str(caught.value) == "the item kind does not match the parts given"
