"""Path normal form (pure): percent normalisation, then RFC 3986 section 5.2.4 dot segments.

Dot segments are removed after the escapes are normalised, so ``%2e%2E`` counts as ``..``. A ``..``
above the root is dropped. Case is kept; a trailing ``/`` is kept and is significant (``/docs`` and
``/docs/`` are two URLs); empty segments are kept; ``/index.html`` is not folded into ``/``. The
path of a URL with an authority is ``/`` when empty.
"""

from __future__ import annotations

from brain.connectors.web import percent_policy


def remove_dot_segments(path: str) -> str:
    """RFC 3986 section 5.2.4 for an absolute path (one pass, linear in the input)."""
    output: list[str] = []
    segments = path.split("/")
    # path starts with "/", so segments[0] is "" and stands for the root.
    last = len(segments) - 1
    for index, segment in enumerate(segments[1:], start=1):
        if segment == ".":
            if index == last:
                output.append("")
        elif segment == "..":
            if output:
                output.pop()
            if index == last:
                output.append("")
        else:
            output.append(segment)
    return "/" + "/".join(output)


def normalise_path(raw: str) -> str:
    """The normal form of the path of a URL with an authority (``raw`` may be empty)."""
    if raw == "":
        return "/"
    escaped = percent_policy.normalise_component(raw, percent_policy.PATH_ALLOWED)
    if not escaped.startswith("/"):
        escaped = "/" + escaped
    return remove_dot_segments(escaped)
