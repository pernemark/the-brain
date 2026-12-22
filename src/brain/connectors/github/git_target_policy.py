"""Which repositories are synced, and from where (``docs/work/M05-4.md`` decisions 1, 6 and 9).
Pure: no I/O.

:func:`target` gives a :class:`GitTarget` for a repository record already bound to its id
(``inventory`` checked ``id`` and ``owner.id``), or the reason its files are not listed, checked
in this order:

- ``name_unusable``: M05-3 marks the repository unusable (its login or name), or the name starts
  with ``-`` (the mirror store refuses such a URL segment);
- ``disabled``: ``disabled`` is not exactly ``False``;
- ``branch_unusable``: ``default_branch`` is not exactly a non-empty ``str``.

The mirror key is ``r<repository id>``, built only from the checked id: a name, login or URL
never chooses it. The URL is ``<web origin>/<login>/<name>.git`` from the record just listed. The
post-sync check compares ``id``, ``owner.id``, ``owner.login`` and ``name`` of a fresh record with
the values the URL was built from (:func:`same_repository`).
"""

from __future__ import annotations

from dataclasses import dataclass

from brain.connectors.github import repository_policy as repos

DISABLED = "disabled"
BRANCH_UNUSABLE = "branch_unusable"
NAME_UNUSABLE = repos.NAME_UNUSABLE
TOO_LARGE = "too_large"
TOO_MANY = "too_many"
INTEGRITY = "integrity"
MARKER_REASONS = (DISABLED, BRANCH_UNUSABLE, NAME_UNUSABLE, TOO_LARGE, TOO_MANY, INTEGRITY)


@dataclass(frozen=True, repr=False)
class GitTarget:
    """One repository to sync: its id, mirror key, URL, branch, ``<login>/<name>``, web origin
    and the owner id the post-sync check expects. ``repr`` shows none of them."""

    repository_id: int
    key: str
    url: str
    branch: str
    full: str
    origin: str
    owner_id: int
    login: str
    name: str

    def __repr__(self) -> str:
        return "<GitTarget>"


def mirror_key(repository_id: int) -> str:
    return f"r{repository_id}"


def target(record: dict[str, object], repository_id: int, web_origin: str) -> GitTarget | str:
    """The repository's :class:`GitTarget`, or the reason it has none (module docstring)."""
    described = repos.describe(record, repository_id, web_origin)
    owner = record.get("owner")
    name = record.get("name")
    if not described.usable or type(owner) is not dict or type(name) is not str:
        return NAME_UNUSABLE
    if name.startswith("-"):
        return NAME_UNUSABLE
    if record.get("disabled") is not False:
        return DISABLED
    branch = record.get("default_branch")
    if type(branch) is not str or not branch:
        return BRANCH_UNUSABLE
    login = owner.get("login")
    owner_id = owner.get("id")
    if type(login) is not str or type(owner_id) is not int:
        return NAME_UNUSABLE
    return GitTarget(
        repository_id=repository_id,
        key=mirror_key(repository_id),
        url=f"{web_origin}/{described.path}.git",
        branch=branch,
        full=described.path,
        origin=web_origin,
        owner_id=owner_id,
        login=login,
        name=name,
    )


def _same(value: object, expected: object) -> bool:
    return type(value) is type(expected) and value == expected


def same_repository(record: object, found: GitTarget) -> bool:
    """``record`` (a fresh ``GET /repositories/{id}``) names the repository ``found`` was built
    from: the same ``id``, ``owner.id``, ``owner.login`` and ``name``, compared exactly."""
    if type(record) is not dict:
        return False
    owner = record.get("owner")
    if type(owner) is not dict:
        return False
    return (
        _same(record.get("id"), found.repository_id)
        and _same(owner.get("id"), found.owner_id)
        and _same(owner.get("login"), found.login)
        and _same(record.get("name"), found.name)
    )
