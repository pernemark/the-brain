"""The Jira Cloud connector's own errors (M06-12; "Connector items" rule 7).

Every message is fixed text: no key, name, id, URL, path, account, principal, token or content. A
reason code, where given, is a fixed identifier from :data:`ERROR_REASONS`.
"""

from __future__ import annotations

from types import MappingProxyType

from brain.core.connector_api import ConnectorError, SettingsRefused

ERROR_REASONS = MappingProxyType(
    {
        "config": "the Jira Cloud source configuration is not valid",
        "project": "a configured Jira project is missing or not understood, or none can be read",
        "site": "the configured API address does not belong to the configured Jira site",
        "sign_in": "Jira did not accept the account and token",
        "status": "Jira answered with an unexpected status",
        "server_error": "Jira answered with a server error",
        "malformed": "Jira answered with a malformed response",
        "listing": "a Jira listing could not be read to its end",
        "budget": "a Jira contract call passed its request budget",
        "fetch": "the request to Jira failed",
        "unrequestable": "a value cannot be requested from Jira",
        "ref": "the item reference is not one of this connector's",
    }
)

# The setting that a reason is about, where the reason says it.
_SETTINGS = MappingProxyType({"project": "projects", "site": "api_base_url"})


class JiraCloudError(ConnectorError):
    """The connector could not complete the call; ``reason`` is a key of :data:`ERROR_REASONS`
    and the text is its value."""

    def __init__(self, reason: str) -> None:
        if reason not in ERROR_REASONS:
            reason = "status"
        super().__init__(ERROR_REASONS[reason])
        self.reason = reason

    def __reduce__(self) -> str | tuple[object, ...]:
        return (type(self), (self.reason,))


class JiraCloudConfigError(JiraCloudError, SettingsRefused):
    """The source configuration, a configured project or the API address is not valid."""

    def __init__(self, reason: str, setting: object = None) -> None:
        super().__init__(reason)
        if setting is None:
            setting = _SETTINGS.get(self.reason)
        SettingsRefused.__init__(self, ERROR_REASONS[self.reason], setting)

    def __reduce__(self) -> str | tuple[object, ...]:
        return (type(self), (self.reason, self.setting))


class JiraCloudTransient(JiraCloudError):
    """Jira answered 5xx; the run may be retried. A 429 is the contract's ``RateLimited``."""
