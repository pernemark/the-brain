"""The Confluence Cloud connector's own errors ("Connector items" rule 7).

Every message is fixed text: no key, title, name, id, URL, path, account, principal, token or
content. The reason code is a fixed identifier from :data:`ERROR_REASONS`.
"""

from __future__ import annotations

from types import MappingProxyType

from brain.core.connector_api import ConnectorError, SettingsRefused

ERROR_REASONS = MappingProxyType(
    {
        "config": "the Confluence Cloud source configuration is not valid",
        "space": "a configured Confluence Cloud space is missing, archived or personal",
        "site": "the Confluence Cloud API does not answer for the configured site",
        "account": "the Confluence Cloud token is not signed in as one account",
        "status": "Confluence Cloud answered with an unexpected status",
        "server_error": "Confluence Cloud answered with a server error",
        "malformed": "Confluence Cloud answered with a malformed response",
        "listing": "a Confluence Cloud listing could not be read to its end",
        "budget": "a Confluence Cloud contract call passed its request budget",
        "fetch": "the request to Confluence Cloud failed",
        "unrequestable": "a value cannot be requested from Confluence Cloud",
        "ref": "the item reference is not one of this connector's",
    }
)

# The setting that a reason is about, where the reason says it.
_SETTINGS = MappingProxyType({"space": "spaces", "site": "api_base_url"})


class ConfluenceCloudError(ConnectorError):
    """The connector could not complete the call; ``reason`` is a key of
    :data:`ERROR_REASONS` and the text is its value."""

    def __init__(self, reason: str) -> None:
        if reason not in ERROR_REASONS:
            reason = "status"
        super().__init__(ERROR_REASONS[reason])
        self.reason = reason

    def __reduce__(self) -> str | tuple[object, ...]:
        return (type(self), (self.reason,))


class ConfluenceCloudConfigError(ConfluenceCloudError, SettingsRefused):
    """The source configuration, a configured space or the site of the API is not right."""

    def __init__(self, reason: str, setting: object = None) -> None:
        super().__init__(reason)
        if setting is None:
            setting = _SETTINGS.get(self.reason)
        SettingsRefused.__init__(self, ERROR_REASONS[self.reason], setting)

    def __reduce__(self) -> str | tuple[object, ...]:
        return (type(self), (self.reason, self.setting))


class ConfluenceCloudTransient(ConfluenceCloudError):
    """Confluence Cloud answered 5xx; the run may be retried."""
