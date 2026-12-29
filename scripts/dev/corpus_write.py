"""The files of the corpus and their account, ``SOURCES.toml``."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

MAX_FILE = 1024 * 1024
MAX_TOTAL = 10 * 1024 * 1024


@dataclass
class Part:
    name: str
    directory: str
    address: str
    version: str
    rule: str
    licence: str
    attribution: str
    changed: str
    files: Mapping[str, bytes]


def write(
    out: Path,
    parts: list[Part],
    before: Mapping[str, Any],
    now: datetime,
    clear: Callable[[Path], None],
) -> list[str]:
    """Writes every file and ``SOURCES.toml``; the names of the parts that changed since
    ``before``. A part that did not change keeps the time of its recording."""
    every = {path: data for part in parts for path, data in part.files.items()}
    if len(every) != sum(len(part.files) for part in parts):
        raise ValueError("two parts write the same path")
    if any(len(data) > MAX_FILE for data in every.values()):
        raise ValueError("a file over 1 MiB")
    if sum(map(len, every.values())) > MAX_TOTAL:
        raise ValueError("the corpus is over 10 MiB")
    earlier = {f["path"]: f["sha256"] for f in before.get("file", [])}
    times = {p["name"]: p["recorded"] for p in before.get("part", [])}
    moved = []
    lines = [
        "# Written by scripts/dev/corpus_record.py. Every file of this directory but README.md,",
        "# access.toml, manifest.toml and this one is listed here, with the part it belongs to.",
        "format = 1",
    ]
    for part in parts:
        same = part.name in times and all(
            earlier.get(path) == hashlib.sha256(data).hexdigest()
            for path, data in part.files.items()
        )
        if part.name in times and not same:
            moved.append(part.name)
        recorded = times[part.name] if same else now.strftime("%Y-%m-%dT%H:%M:%SZ")
        lines += ["", "[[part]]"]
        for key, value in (
            ("name", part.name),
            ("directory", part.directory),
            ("address", part.address),
            ("version", part.version),
            ("rule", part.rule),
            ("recorded", recorded),
            ("licence", part.licence),
            ("attribution", part.attribution),
            ("changed", part.changed),
        ):
            lines.append(f"{key} = {json.dumps(value, ensure_ascii=False)}")
    clear(out)
    names = {path: part.name for part in parts for path in part.files}
    for path, data in sorted(every.items()):
        target = out / path
        if not target.resolve().is_relative_to(out.resolve()):
            raise ValueError("a path that leaves the corpus")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        lines += [
            "",
            "[[file]]",
            f"path = {json.dumps(path, ensure_ascii=False)}",
            f"part = {json.dumps(names[path])}",
            f"bytes = {len(data)}",
            f'sha256 = "{hashlib.sha256(data).hexdigest()}"',
        ]
    (out / "SOURCES.toml").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return moved
