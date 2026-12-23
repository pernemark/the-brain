"""The rank of code search candidates (``docs/work/M08-6.md`` decision 4). Pure: no I/O.

Zoekt's order is never used: it is close to the order of its documents. The path is the catalog's,
and the candidates are verified ones only.
"""

from __future__ import annotations

from uuid import UUID


def _step(path: str, text: str) -> int:
    """How well ``path`` matches ``text``, both case-folded: the file name is the text, the file
    name without its last extension is, the file name holds it, the path holds it, the rest."""
    name = path.rpartition("/")[2]
    if name == text:
        return 0
    stem, dot, _ = name.rpartition(".")
    if dot and stem == text:  # a leading dot is no extension: the stem is then empty
        return 1
    if text in name:
        return 2
    return 3 if text in path else 4


def rank_key(path: str, asset: UUID, text: str) -> tuple[int, int, str, str]:
    """Sorts the best candidate first: the step, then the shorter path, then the path by code
    point, then the asset id."""
    return _step(path.casefold(), text.casefold()), len(path), path, str(asset)
