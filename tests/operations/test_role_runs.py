"""Every process works as its role (M12-36 criterion 3): the work of each role ends as it does with
the owner's rights, and the server refuses nothing. The worker and the console are run as processes
too, in ``tests/worker/test_database_roles.py``. Real services, synthetic data."""

from __future__ import annotations

from pathlib import Path

import pytest

from brain.operations import database_roles
from brain.operations.database_grants_policy import Role
from tests.operations.database_role_support import granted_database, role_set
from tests.operations.role_work import Place, denials
from tests.operations.role_works import WORKS

pytestmark = pytest.mark.anyio


@pytest.mark.parametrize("role", Role)
async def test_the_work_of_the_role(role: Role, tmp_path: Path) -> None:
    with role_set() as roles, granted_database(roles) as url:
        with denials() as refused:
            async with WORKS[role](Place(roles, url, tmp_path)) as work:
                await work()
        assert refused == []
        assert database_roles.execute("check", roles.prefix, conninfo=url) == []
