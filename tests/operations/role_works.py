"""The work of every role (M12-36): the one list that the runs and the minimum go through."""

from __future__ import annotations

from brain.operations.database_grants_policy import Role
from tests.operations.role_work import MakeWork, api_work, metrics_work
from tests.operations.role_work_commands import operator_work, purge_work
from tests.operations.role_work_console import console_work
from tests.operations.role_work_worker import worker_work

WORKS: dict[Role, MakeWork] = {
    Role.API: api_work,
    Role.WORKER: worker_work,
    Role.CONSOLE: console_work,
    Role.METRICS: metrics_work,
    Role.OPERATOR: operator_work,
    Role.PURGE: purge_work,
}
