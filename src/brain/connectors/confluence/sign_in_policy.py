"""Whether an answer of Confluence refused a user name and password (``docs/work/M06-18.md``). Pure.

Read for a source that signs in with a password only. A ``401`` is a refusal. So is the login
reason Confluence puts in a header, at any status: after several failed attempts it asks for a
CAPTCHA and then refuses every password, the right one too (:data:`LOCKED`; the vendor's
knowledge base names this value); and an answer that is not a 401 but says the sign-in did not
hold would be an answer to somebody else.

So is an answer to a request that held the password which is not one of the API's, and which the
fetch layer refuses or the client cannot take for one (``docs/work/M06-23.md`` decisions 1, 2):
Confluence may count it as a failed sign-in too.
"""

from __future__ import annotations

from brain.core.connector_api import HttpResponse

HEADER = "x-seraph-loginreason"
REFUSED = "sign_in"
LOCKED = "sign_in_locked"
_LOCKED_VALUE = "AUTHENTICATION_DENIED"
_REFUSED_VALUES = frozenset({"AUTHENTICATED_FAILED", "AUTHORISATION_FAILED"})
API_MEDIA_TYPE = "application/json"
# The fetch layer's reasons that only an answer can cause, to a request that held the password,
# and that no answer of the API has (M06-23 decision 1). The other reasons are faults of the
# network or of one item (decision 2).
_REFUSED_FAILURES = frozenset(
    {
        "redirect_limit",
        "redirect_loop",
        "redirect_downgrade",
        "redirect_url",
        "encoding",
        "content_type",
        "headers_too_large",
    }
)


def failed_sign_in(reason: str) -> str | None:
    """:data:`REFUSED` or None, for a request that the fetch layer ended with ``reason``."""
    return REFUSED if reason in _REFUSED_FAILURES else None


def other_than_api(response: HttpResponse) -> str | None:
    """:data:`REFUSED` or None, for an API read: a ``200`` of another media type is a sign-in
    page or the like. A ``5xx`` with HTML is a fault of the server and no refusal."""
    if response.status == 200 and response.media_type != API_MEDIA_TYPE:
        return REFUSED
    return None


def refusal(response: HttpResponse) -> str | None:
    """:data:`LOCKED`, :data:`REFUSED` or None; the header's value goes no further."""
    given = {part.strip() for value in response.header_values(HEADER) for part in value.split(",")}
    if _LOCKED_VALUE in given:
        return LOCKED
    if response.status == 401 or given & _REFUSED_VALUES:
        return REFUSED
    return None
