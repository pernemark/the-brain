"""Synthetic builders shared by the evaluation tests. All links use the reserved example.org."""

from __future__ import annotations

from pathlib import Path

VALID = """\
# SYNTHETIC test task.
format = 1
id = "t1"
title = "Synthetic task"
origin = "synthetic"
corpus = "synthetic-test"
caller = "planner"
work_item = "A synthetic work item."

[[queries]]
text = "alpha"

[[essential]]
link = "https://a.example.org/one"
source_type = "web"
marked_by = "reviewer-a"
"""


def link(name: str) -> str:
    return f"https://a.example.org/{name}"


def task_text(
    task_id: str = "t1",
    *,
    queries: int = 1,
    essential: tuple[tuple[str, str], ...] = (("one", "web"),),
    forbidden: tuple[str, ...] = (),
    corpus: str = "synthetic-test",
    origin: str = "public-corpus",
) -> str:
    parts = [
        "format = 1",
        f'id = "{task_id}"',
        'title = "Synthetic task"',
        f'origin = "{origin}"',
        f'corpus = "{corpus}"',
        'caller = "planner"',
        'work_item = "A synthetic work item."',
    ]
    for i in range(queries):
        parts += ["[[queries]]", f'text = "query {i}"']
    for name, kind in essential:
        parts += [
            "[[essential]]",
            f'link = "{link(name)}"',
            f'source_type = "{kind}"',
            'marked_by = "reviewer-a"',
        ]
    for name in forbidden:
        parts += ["[[forbidden]]", f'link = "{link(name)}"']
    return "\n".join(parts) + "\n"


def write(directory: Path, task_id: str, text: str) -> Path:
    path = directory / f"{task_id}.toml"
    path.write_text(text, encoding="utf-8")
    return path
