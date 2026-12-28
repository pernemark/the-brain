"""Which secrets a source's connector may read: the operator's binding (``docs/work/M12-7.md``).

Pure rules, no I/O (code rule 3). The catalog stores a binding (``catalog.secret_bindings``); the
engine applies these rules to it (``brain.core.engine_source``).

Threat model. The author of a source's configuration may be less trusted than the operator. Such
an author could name any secret file under a ``*_ref`` key and point a host, URL or path of the
configuration wherever they like. So the configuration alone never decides what a connector may
read: the operator binds a list of names to the source, outside the configuration, and the binding
pins the configuration it was made for (:func:`config_digest`). Any change of the configuration
(a ``base_url``, a path) voids the binding until the operator binds again. This is no defence
against hostile code running in the worker process.

The rule (:func:`effective_names`): the names a source's connector may read are those referenced
under its ``*_ref`` keys that are also in a *current* binding, less the platform secret names
(referenced & bound - platform). No binding, an outdated binding or a binding that cannot be read
gives nothing (spec D5: fail closed).

Two directories (``docs/work/M13-2.md``). A name is a file the operator placed in
``BRAIN_SECRETS_DIR``, or a credential the operator entered in the console, stored in
``BRAIN_SOURCE_SECRETS_DIR`` under the reserved name ``ui.<source id>.<field>``. The rule above is
the same for both, with one addition: a reserved name that is not the binding's own source's is
never effective, so neither a configuration nor a binding row gives a source another source's
entered credential. Storing a new value under a bound name changes no name and no configuration,
so the binding stays current and the next job reads the new value.

Timing. The engine reads the binding at the start of each job, with the source row. An unbind or a
configuration change takes effect at the next job; a job already running keeps its reader, and a
connector may hold a value it already read. Rotating the credential at its source is the
operator's real revocation.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from brain.core.source_secret_names_policy import is_foreign

# Every name the platform reads with `brain.config.read_secret` (an architecture rule keeps this
# complete): the database password, the content store's two keys, the operator listener's two tokens
# (`brain.core.operator_token`), the callers' token digests (`brain.core.caller_tokens`)
# and the OpenSearch password (`brain.search.search_credential`).
# Never a source's secret.
PLATFORM_SECRET_NAMES: frozenset[str] = frozenset(
    {
        "database_password",
        "content_store_access_key",
        "content_store_secret_key",
        "operator_token",
        "operator_mcp_token",
        "caller_tokens",
        "search_password",
    }
)
MAX_BOUND_NAMES = 64

NONE = "none"
OUTDATED = "outdated"
PARTIAL = "partial"


@dataclass(frozen=True, repr=False)
class Binding:
    """The names the operator bound to one source, and the digest of the configuration they were
    bound for. ``repr`` and ``str`` show the source id and the count only."""

    source_id: UUID
    names: frozenset[str]
    config_digest: str

    def __repr__(self) -> str:
        return f"<Binding {self.source_id} {len(self.names)} names>"

    def __str__(self) -> str:
        return self.__repr__()


def config_digest(connector_type: str, config: Mapping[str, Any]) -> str:
    """SHA-256 (hex) of the canonical JSON of the connector type and the configuration.

    Computed from the source row as read from PostgreSQL, at bind and at use, never from a
    caller's own copy. ``NaN`` and infinities are refused (``ValueError``)."""
    canonical = json.dumps(
        {"connector_type": connector_type, "config": config},
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
        allow_nan=False,
    )
    return hashlib.sha256(canonical.encode("ascii")).hexdigest()


def platform_secret_names(settings_named: str | None = None) -> frozenset[str]:
    """:data:`PLATFORM_SECRET_NAMES` plus a platform secret a setting names (the embeddings
    credential, ``BRAIN_EMBEDDINGS_CREDENTIAL_REF``), when one is set."""
    return (
        PLATFORM_SECRET_NAMES
        if settings_named is None
        else PLATFORM_SECRET_NAMES | {settings_named}
    )


def is_current(binding: Binding | None, current_digest: str) -> bool:
    return binding is not None and binding.config_digest == current_digest


def effective_names(
    referenced: frozenset[str],
    binding: Binding | None,
    current_digest: str,
    settings_named: str | None = None,
) -> frozenset[str]:
    """Referenced & bound - platform names (:func:`platform_secret_names`, the settings-named
    credential included) - reserved names that are not the binding's own source's; empty when there
    is no binding or it is outdated."""
    if binding is None or not is_current(binding, current_digest):
        return frozenset()
    usable = (referenced & binding.names) - platform_secret_names(settings_named)
    return frozenset(name for name in usable if not is_foreign(name, binding.source_id))


def binding_state(
    referenced: frozenset[str],
    binding: Binding | None,
    current_digest: str,
    effective: frozenset[str],
) -> str | None:
    """Why some referenced names are not effective (``none``, ``outdated``, ``partial``), or None
    when every referenced name is. For the job-start log line, which names no secret."""
    if not referenced - effective:
        return None
    if binding is None:
        return NONE
    return PARTIAL if is_current(binding, current_digest) else OUTDATED
