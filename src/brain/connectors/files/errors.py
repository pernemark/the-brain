"""The file-share connector's own errors: fixed text only (``docs/work/M04-6.md`` criterion 13).

No message names a path, a file name, an id, a number or content, because ``CheckedConnector``
passes a ``ConnectorError`` message through unchanged. Every error is raised outside the ``except``
block that caught its trigger, so it carries no ``__cause__`` or ``__context__`` (an ``OSError``
holds the file name).
"""

from __future__ import annotations

from brain.core.connector_api import (
    ConnectorError,
    ItemDenied,
    ItemGone,
    ItemTooLarge,
    PermissionSettingsRefused,
    PermissionUnknown,
    SettingsRefused,
)


class ConfigError(SettingsRefused):
    def __init__(self, setting: object = None) -> None:
        super().__init__("the file share configuration is not valid", setting)

    def __reduce__(self) -> str | tuple[object, ...]:
        return (type(self), (self.setting,))


class RootUnavailable(ConnectorError):
    def __init__(self) -> None:
        super().__init__("the file share root is unavailable")


class EnvironmentRefused(RootUnavailable):
    """ "Root unavailable" for a process environment the SMB backend refuses
    (``docs/work/M04-20.md`` decision 19): the text names the variable, one of
    ``smb_env_policy``'s three fixed names, never its value."""

    def __init__(self, variable: str) -> None:
        ConnectorError.__init__(
            self,
            "the file share root is unavailable: the SMB backend refuses the environment "
            f"variable {variable}",
        )


class ListingFailed(ConnectorError):
    """Also when the confirmation of a group of ``permissions_of`` fails (``groups.run``)."""

    def __init__(self) -> None:
        super().__init__("the file share could not be listed")


class ItemUnavailable(ConnectorError):
    def __init__(self) -> None:
        super().__init__("the file is unavailable")


class ReadFailed(ConnectorError):
    def __init__(self) -> None:
        super().__init__("the file could not be read")


def too_large() -> ItemTooLarge:
    return ItemTooLarge("the file is larger than the item size limit")


def denied() -> ItemDenied:
    return ItemDenied("the platform may not read the file")


NO_EVIDENCE = "the file share connector reports no permission evidence"


def no_evidence() -> PermissionUnknown:
    return PermissionUnknown(NO_EVIDENCE)


def no_evidence_settings(setting: str | None) -> PermissionSettingsRefused:
    return PermissionSettingsRefused(NO_EVIDENCE, setting)


def gone() -> ItemGone:
    """Only for a ref without a path whose known item is deleted (``docs/work/M04-8.md``)."""
    return ItemGone("the file was deleted from the file share")
