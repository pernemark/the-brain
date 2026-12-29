"""Whether an answer of Jira refused a user name and password (``docs/work/M06-17.md`` 4). Pure.

Read for a source that signs in with a password only. A ``401`` is a refusal. So is the login
reason Jira puts in a header, at any status: after several failed attempts Jira can ask for a
CAPTCHA and then refuses every password, the right one too (:data:`LOCKED`); and an answer that is
not a 401 but says the sign-in did not hold would be an answer to somebody else.
"""

from __future__ import annotations

from brain.core.connector_api import HttpResponse

HEADER = "x-seraph-loginreason"
REFUSED = "sign_in"
LOCKED = "sign_in_locked"
_LOCKED_VALUE = "AUTHENTICATION_DENIED"
_REFUSED_VALUES = frozenset({"AUTHENTICATED_FAILED", "AUTHORISATION_FAILED"})


def refusal(response: HttpResponse) -> str | None:
    """:data:`LOCKED`, :data:`REFUSED` or None; the header's value goes no further."""
    given = {part.strip() for value in response.header_values(HEADER) for part in value.split(",")}
    if _LOCKED_VALUE in given:
        return LOCKED
    if response.status == 401 or given & _REFUSED_VALUES:
        return REFUSED
    return None
