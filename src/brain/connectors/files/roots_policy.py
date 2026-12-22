"""The covering allowed root of a configured local root (pure; ``docs/work/M04-10.md`` decision 3).

The operator's list (``source.local_roots``, M04-16) answers only "is this path allowed". The
covering allowed root of a configured root is its shortest prefix, cut at a ``/``, that the list
allows: because the list allows an allowed root and everything under it, that shortest prefix is
itself an allowed root. The local backend checks that every directory from the covering root down
to the configured root lies on the covering root's volume and mount (``local_volume``), so a mount
point below an allowed root never widens it.

When the operator lists both ``/srv`` and ``/srv/share``, the covering root of ``/srv/share/a`` is
``/srv``; if ``/srv/share`` is a separate mount the root is then refused. That refuses more, never
less. No I/O: only ``allows`` is called, on the given prefixes.
"""

from __future__ import annotations

from collections.abc import Callable

SEPARATOR = "/"


def prefixes(root: str) -> list[str]:
    """Every prefix of the absolute ``root`` cut at a ``/``, shortest first, ``root`` last
    (``/srv/a`` gives ``/srv``, ``/srv/a``); none for a path that is not absolute or is ``/``."""
    if type(root) is not str or not root.startswith(SEPARATOR) or root == SEPARATOR:
        return []
    parts = root[1:].split(SEPARATOR)
    return [SEPARATOR + SEPARATOR.join(parts[: depth + 1]) for depth in range(len(parts))]


def covering(root: str, allows: Callable[[str], bool]) -> str | None:
    """The shortest prefix of ``root`` that ``allows`` accepts, or ``None`` when there is none."""
    for prefix in prefixes(root):
        if allows(prefix):
            return prefix
    return None


def depth(path: str) -> int:
    """The number of components of the absolute ``path`` (``/srv/a`` has 2)."""
    return len(prefixes(path))
