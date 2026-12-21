"""The one check that a recorded run belongs to a task set (shared by every scoring entry)."""

from __future__ import annotations

from brain.evaluation.run_record import RUN_FORMAT, InvalidRun, RecordedRun
from brain.evaluation.tasks import TaskSet

__all__ = ["check_run_belongs"]


def check_run_belongs(tasks: TaskSet, run: RecordedRun) -> None:
    """Refuse (``InvalidRun``, fixed text) a run of another task set or corpus, or one whose
    queries are not exactly the set's ``(task, index)`` pairs in order."""
    expected = [(t.id, i) for t in tasks.tasks for i in range(len(t.queries))]
    if (
        run.format != RUN_FORMAT
        or run.task_set_digest != tasks.digest
        or run.corpus != tasks.corpus
        or [(q.task, q.index) for q in run.queries] != expected
    ):
        raise InvalidRun("the recorded run does not belong to this task set")
