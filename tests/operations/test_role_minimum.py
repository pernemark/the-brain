"""M12-36 criterion 4 for the roles that a page or a scrape uses: without any one right the role's
work fails. ``role_minimum.py`` does the same for the other three by hand."""

from __future__ import annotations

import pytest

from brain.operations.database_grants_policy import Role
from tests.operations.role_minimum import minimum

pytestmark = pytest.mark.anyio


@pytest.mark.parametrize("role", [Role.API, Role.METRICS, Role.CONSOLE])
async def test_no_right_is_superfluous(role: Role) -> None:
    assert await minimum(role) == []
