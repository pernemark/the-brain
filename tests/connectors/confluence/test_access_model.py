"""Input model checks of the Confluence mapping (M06-1 criterion 2).

Synthetic: invented names under ``example.org``; see ``cases.py``.
"""

from __future__ import annotations

import pytest
from tests.connectors.confluence.cases import malformed

from brain.connectors.confluence import map_access
from brain.core.connector_api import PermissionUnknown

CASES = malformed()


def test_case_list_covers_criterion_two() -> None:
    labels = {label for label, _, _ in CASES}
    assert len(labels) == len(CASES)
    for needed in (
        "duplicate node id",
        "content among its ancestors",
        "ancestor in another space",
        "blog post with ancestors",
        "attachment with no container",
        "container not a page or blog post",
        "status str subclass",
        "anonymous flag bool subclass",
        "naive time",
        "future time",
        "instance not str",
    ):
        assert needed in labels


@pytest.mark.parametrize(("label", "value", "expected"), CASES, ids=[c[0] for c in CASES])
def test_malformed_input_is_unknown(label: str, value: object, expected: type[Exception]) -> None:
    assert expected is PermissionUnknown
    with pytest.raises(PermissionUnknown) as caught:
        map_access(value)  # type: ignore[arg-type]
    assert type(caught.value) is PermissionUnknown, label
    assert caught.value.__cause__ is None
    assert caught.value.__context__ is None
