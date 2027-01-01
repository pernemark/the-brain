"""The kit's rule for refused settings (``docs/work/M12-124.md``).

A source whose configuration the connector refuses ends every call in ``SettingsRefused``: the
four contract calls, and ``permissions_of`` where the connector has it, each with the same
``setting``, which is a name or None. ``still_gives``, whose every error the core turns into
"nobody", raises it or gives nobody. A scenario gives such a source as ``Scenario.refused``
(rule ``settings-refused``); :func:`check_refused` asks one connector by itself.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable

from brain.core.connector_api import Connector, ItemRef, SettingsRefused, Source
from brain.testing.connector_contract_failure import ContractFailure

__all__ = ["check_refused"]

RULE = "settings-refused"


async def _setting(name: str, call: Callable[[], Awaitable[object]]) -> str | None:
    """The ``setting`` of the ``SettingsRefused`` that ``call`` ends in."""
    detail = f"{name} gave a result for settings that are refused"
    try:
        await call()
    except SettingsRefused as error:
        return error.setting
    except Exception:
        detail = f"{name} raised an exception other than SettingsRefused for refused settings"
    raise ContractFailure(RULE, detail)


async def check_refused(connector: Connector, source: Source, ref: ItemRef) -> str | None:
    """The ``setting`` that every call of ``connector`` names for ``source``."""
    calls: dict[str, Callable[[], Awaitable[object]]] = {
        "discover": lambda: connector.discover(source),
        "changes": lambda: connector.changes(source, None),
        "fetch": lambda: connector.fetch(source, ref),
        "permissions": lambda: connector.permissions(source, ref),
    }
    group = getattr(connector, "permissions_of", None)
    if group is not None and getattr(connector, "answers_groups", True):
        calls["permissions_of"] = lambda: group(source, (ref,))
    found = {await _setting(name, call) for name, call in calls.items()}
    if len(found) != 1:
        raise ContractFailure(RULE, "the calls name different settings")
    still = getattr(connector, "still_gives", None)
    if still is not None and getattr(connector, "answers_still_gives", True):
        given: object = frozenset()
        try:
            given = await still(source, (ref,))
        except SettingsRefused:
            pass
        except Exception:
            given = None
        if given is None or given:
            raise ContractFailure(RULE, "still_gives answered for settings that are refused")
    return found.pop()
