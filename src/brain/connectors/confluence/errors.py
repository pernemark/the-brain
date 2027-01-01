"""The Confluence connector's own errors (M06-2 decision 6; "Connector items" rule 7).

Every message is fixed text: no key, title, name, id, URL, path, principal, token or content. The
reason code is a fixed identifier from :data:`ERROR_REASONS`.
"""

from __future__ import annotations

from types import MappingProxyType

from brain.core.connector_api import ConnectorError, SettingsRefused

ERROR_REASONS = MappingProxyType(
    {
        "config": "the Confluence source configuration is not valid",
        "space": "a configured Confluence space is missing, archived or personal",
        "status": "Confluence answered with an unexpected status",
        "server_error": "Confluence answered with a server error",
        "sign_in": "Confluence refused the user name and password",
        "sign_in_locked": "Confluence refuses the password of this account until its failed "
        "logins are reset",
        "malformed": "Confluence answered with a malformed response",
        "listing": "a Confluence listing could not be read to its end",
        "budget": "a Confluence contract call passed its request budget",
        "fetch": "the request to Confluence failed",
        "unrequestable": "a value cannot be requested from Confluence",
        "ref": "the item reference is not one of this connector's",
        "download": "the Confluence attachment download link is not accepted",
        "attachment_type": "Confluence answered a download with an HTML page, not the attachment",
    }
)

# The setting that a reason is about, where the reason says it.
_SETTINGS = MappingProxyType({"space": "spaces"})


class ConfluenceError(ConnectorError):
    """The Confluence connector could not complete the call; ``reason`` is a key of
    :data:`ERROR_REASONS` and the text is its value."""

    def __init__(self, reason: str) -> None:
        if reason not in ERROR_REASONS:
            reason = "status"
        super().__init__(ERROR_REASONS[reason])
        self.reason = reason

    def __reduce__(self) -> str | tuple[object, ...]:
        return (type(self), (self.reason,))


class ConfluenceConfigError(ConfluenceError, SettingsRefused):
    """The source configuration, or a configured space, is not valid (decision 1)."""

    def __init__(self, reason: str, setting: object = None) -> None:
        super().__init__(reason)
        if setting is None:
            setting = _SETTINGS.get(self.reason)
        SettingsRefused.__init__(self, ERROR_REASONS[self.reason], setting)

    def __reduce__(self) -> str | tuple[object, ...]:
        return (type(self), (self.reason, self.setting))


class ConfluenceTransient(ConfluenceError):
    """Confluence answered 5xx; the run may be retried."""
