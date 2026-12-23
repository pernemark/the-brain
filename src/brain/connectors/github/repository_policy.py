"""Repository ids, paths, titles, links, revisions and the repository view (``docs/work/M05-3.md``
decisions 5 and 8). Pure: no I/O.

- Item and collection id: ``repo/<id>``, the numeric id in decimal with no sign and no leading
  zero. :func:`parse_external_id` accepts exactly that form (``repo/07``, ``repo/+7``, a fullwidth
  digit, ``repo/7/`` and ``repo/0`` are refused).
- Path, title and collection name: ``<owner login>/<repository name>``, when the login matches the
  configured-login form and the name matches ``[A-Za-z0-9._-]{1,100}`` and is not made only of
  dots. Any other login or name (NUL, a lone surrogate, a non-ASCII or look-alike character, too
  long, not a ``str``) makes the repository unusable: ``discover`` lists it ``skipped``
  (``name_unusable``, path ``repositories/<id>``, collection ``repository <id>``) and ``changes``
  leaves it out.
- Canonical link: the web origin plus ``/<login>/<name>``.
- Source revision: ``state:<digest>:<access digest>``, each the SHA-256 hex digest of the canonical
  JSON (sorted keys, ASCII, no whitespace) of :data:`REVISION_FIELDS` and of :data:`ACCESS_FIELDS`,
  missing ones as ``null``. The second states the facts ``evidence_policy`` reads from the record
  and that can change; :func:`states_access` compares them (``docs/work/M05-18.md``).
- The view (``fetch``): ``Repository``, ``Default branch``, ``Visibility`` and ``Archived`` lines,
  a blank line and the description; a value of another type is left out, NUL is dropped, a lone
  surrogate becomes U+FFFD, and the UTF-8 bytes are cut at a character boundary.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass

from brain.connectors.github.principal_ids_policy import valid_id
from brain.connectors.github.sync_config_policy import login_ok

PREFIX = "repo/"
NAME_UNUSABLE = "name_unusable"
_EXTERNAL_ID = re.compile(r"repo/([1-9][0-9]{0,18})")
_NAME = re.compile(r"[A-Za-z0-9._-]{1,100}")
_SURROGATE = re.compile("[\ud800-\udfff]")
_REVISION = re.compile(r"state:[0-9a-f]{64}:([0-9a-f]{64})")
REVISION_FIELDS = (
    ("id",),
    ("owner", "login"),
    ("name",),
    ("description",),
    ("default_branch",),
    ("visibility",),
    ("private",),
    ("archived",),
    ("disabled",),
    ("updated_at",),
    ("pushed_at",),
)
ACCESS_FIELDS = (("owner", "id"), ("visibility",), ("private",), ("disabled",))


@dataclass(frozen=True, repr=False)
class Described:
    """What one repository record gives a ``Discovery``, a ``Change`` and a ``FetchedItem``.
    ``usable`` is False when its login or name is unusable (then ``link`` is None)."""

    external_id: str
    usable: bool
    path: str
    label: str
    link: str | None
    revision: str

    def __repr__(self) -> str:
        return "<Described>"


def external_id(repository_id: int) -> str:
    """``repo/<id>`` of a valid id."""
    if not valid_id(repository_id):
        raise ValueError("not a valid GitHub repository id")
    return f"{PREFIX}{repository_id}"


def parse_external_id(value: object) -> int | None:
    """The repository id of exactly ``repo/<id>`` (module docstring), or None."""
    if type(value) is not str:
        return None
    found = _EXTERNAL_ID.fullmatch(value)
    if found is None:
        return None
    repository_id = int(found.group(1))
    return repository_id if valid_id(repository_id) else None


def name_ok(value: object) -> bool:
    """``value`` is exactly a ``str`` repository name of the usable form."""
    if type(value) is not str or _NAME.fullmatch(value) is None:
        return False
    return value.strip(".") != ""


def _field(record: dict[str, object], keys: tuple[str, ...]) -> object:
    value: object = record
    for key in keys:
        if type(value) is not dict or key not in value:
            return None
        value = value[key]
    return value


def _digest(record: dict[str, object], names: tuple[tuple[str, ...], ...]) -> str:
    fields = {".".join(keys): _field(record, keys) for keys in names}
    text = json.dumps(fields, sort_keys=True, ensure_ascii=True, separators=(",", ":"))
    return hashlib.sha256(text.encode("ascii")).hexdigest()


def revision(record: dict[str, object]) -> str:
    """The record's source revision (module docstring)."""
    return f"state:{_digest(record, REVISION_FIELDS)}:{_digest(record, ACCESS_FIELDS)}"


def states_access(source_revision: str | None, record: dict[str, object]) -> bool:
    """``source_revision`` states exactly the access facts of ``record``. A revision of any other
    form, the one without an access digest included, and None state none."""
    found = None if source_revision is None else _REVISION.fullmatch(source_revision)
    return found is not None and found.group(1) == _digest(record, ACCESS_FIELDS)


def describe(record: dict[str, object], repository_id: int, web_origin: str) -> Described:
    """The ids, path, title, link and revision of a record already bound to ``repository_id``."""
    login = _field(record, ("owner", "login"))
    name = _field(record, ("name",))
    state = revision(record)
    item_id = external_id(repository_id)
    if not login_ok(login) or not name_ok(name):
        return Described(
            item_id,
            False,
            f"repositories/{repository_id}",
            f"repository {repository_id}",
            None,
            state,
        )
    full = f"{login}/{name}"
    return Described(item_id, True, full, full, f"{web_origin}/{full}", state)


def clean(value: str) -> str:
    """``value`` with NUL dropped and each lone surrogate replaced by U+FFFD."""
    return _SURROGATE.sub("\ufffd", value.replace("\x00", ""))


def cut(data: bytes, limit: int) -> bytes:
    """``data`` (valid UTF-8) cut to at most ``limit`` bytes at a character boundary."""
    if len(data) <= limit:
        return data
    return data[:limit].decode("utf-8", "ignore").encode("utf-8")


def view(record: dict[str, object], full_name: str, limit: int) -> bytes:
    """The repository view (module docstring), at most ``limit`` bytes of UTF-8."""
    lines = [f"Repository: {full_name}"]
    branch = record.get("default_branch")
    if type(branch) is str:
        lines.append(f"Default branch: {clean(branch)}")
    visibility = record.get("visibility")
    if type(visibility) is str:
        lines.append(f"Visibility: {clean(visibility)}")
    archived = record.get("archived")
    if type(archived) is bool:
        lines.append(f"Archived: {'yes' if archived else 'no'}")
    lines.append("")
    description = record.get("description")
    if type(description) is str:
        lines.append(clean(description))
    return cut("\n".join(lines).encode("utf-8"), limit)
