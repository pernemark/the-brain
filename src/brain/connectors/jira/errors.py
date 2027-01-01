"""The Jira connector's own errors (M06-6 decision 6; "Connector items" rule 7).

Every message is fixed text: no key, name, id, URL, path, principal, token or content. A reason
code, where given, is a fixed identifier from :data:`ERROR_REASONS`.
"""

from __future__ import annotations

from types import MappingProxyType

from brain.core.connector_api import ConnectorError, SettingsRefused

ERROR_REASONS = MappingProxyType(
    {
        "config": "the Jira source configuration is not valid",
        "project": "a configured Jira project is missing, archived or of an unsupported type",
        "sign_in": "Jira refused the user name and password",
        "sign_in_locked": "Jira refuses the password of this account until someone signs in there",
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
_SETTINGS = MappingProxyType({"project": "projects"})


class JiraError(ConnectorError):
    """The Jira connector could not complete the call; ``reason`` is a key of
    :data:`ERROR_REASONS` and the text is its value."""

    def __init__(self, reason: str) -> None:
        if reason not in ERROR_REASONS:
            reason = "status"
        super().__init__(ERROR_REASONS[reason])
        self.reason = reason

    def __reduce__(self) -> str | tuple[object, ...]:
        return (type(self), (self.reason,))


class JiraConfigError(JiraError, SettingsRefused):
    """The source configuration, or a configured project, is not valid (decision 1)."""

    def __init__(self, reason: str, setting: object = None) -> None:
        super().__init__(reason)
        if setting is None:
            setting = _SETTINGS.get(self.reason)
        SettingsRefused.__init__(self, ERROR_REASONS[self.reason], setting)

    def __reduce__(self) -> str | tuple[object, ...]:
        return (type(self), (self.reason, self.setting))


class JiraTransient(JiraError):
    """Jira answered 5xx; the run may be retried. A 429 is the contract's ``RateLimited``."""
