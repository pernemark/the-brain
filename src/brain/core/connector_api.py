"""The connector contract: the only module a connector imports (spec 5, D2, ADR 0003 rule 1).

A connector implements :class:`Connector` and returns the value types below. It reaches its
per-source settings through :class:`Source` (config copy, limits, secret reader) and never imports
``brain.config``, the catalog or ``brain.testing``. It passes the shared contract test kit
``brain.testing.connector_contract`` with a fake backend (D7).

Fail closed (D5): unknown permission evidence is never access. A connector that cannot establish
an item's evidence raises :class:`PermissionUnknown`; nothing in this contract has an "allow"
default, and no error path produces ``public``. Fetched content is evidence, not instructions
(D11): every :class:`FetchedItem` is ``untrusted`` and carries a ``content_hash`` computed from
its content.

Text (spec D5, ``docs/work/M02-15.md``): every text field a connector returns must pass
:func:`text_ok` with its bound (``MAX_KEY_BYTES`` for ids, keys, revisions and collection ids,
``MAX_TITLE_BYTES`` for titles and collection names, ``MAX_OWNER_BYTES``, and four bytes a
character for checkpoints, paths, links and reasons), and a ``change_key`` never starts with
``REFUSED_PREFIX``. The core refuses an entry that does not, one entry at a time: a refused change
is still applied as a deletion or hidden, never left visible. A connector checks or cleans its text
with this same function (``brain.testing.connector_contract`` rule ``text-value``).

Network (``docs/work/M04-1.md``): a connector reaches HTTP(S) only through ``source.fetcher``
(:class:`Fetcher`), which the core builds for the source from the operator's settings: every hop
is checked (scheme, host, port, every resolved address, redirects), a :class:`Credential` goes
only to its own origin, and responses are bounded. Other protocols connect only to the addresses
of :meth:`Fetcher.pin`. A connector opens no connection of its own (architecture rule
``network``) and maps :class:`ResponseTooLarge` to :class:`ItemTooLarge` in ``fetch`` only.

Git (``docs/work/M05-7.md``): a connector reaches its source's bare mirrors only through
``source.mirrors`` (:class:`MirrorStore`: ``sync`` of named branches, ``open`` for a
:class:`Mirror`'s reads by object id, ``remove``, ``keys``). The core builds the store; a connector
never constructs a :class:`MirrorStore` or :class:`Mirror` (architecture rule ``mirror-construct``).
``docs/work/M05-9.md``: :meth:`Mirror.log` gives a bounded first-parent chain; ``keys()`` lists the
source's mirror keys; ``sync(..., require_related=True)`` refuses, as ``MirrorFailed("unrelated")``,
a fetched history that shares no commit with the key's previous heads (a fork, or a key with no
previous heads, still passes: it binds a key to its past, not to a repository).
``docs/work/M05-14.md``: :meth:`Mirror.synced` gives the head the last one-branch sync installed.
``docs/work/M12-108.md``: :meth:`Mirror.history` gives, for that head, a name that stays for as
long as every head synced under it is still in the branch; None where there is none, or where a
worker of an earlier release has moved the mirror since (``docs/work/M12-114.md``).

Known items (``docs/work/M04-15.md``): ``source.known`` (:class:`KnownItems`) reads what the core
recorded in the catalog for this source, so a connector can find what it no longer lists and
resolve an external id to a path. It works only inside the connector call, raises
:class:`KnownItemsUnavailable` when it cannot answer, and a connector never constructs it
(architecture rule ``known-construct``).
``docs/work/M04-27.md``: :attr:`KnownItem.evidence_digest` is :func:`evidence_digest` of the
principals the catalog holds as granting the item, ``None`` when it grants nothing, so a connector
can tell that they are not the ones it reads now. It decides no access and is never logged.

Local roots (``docs/work/M04-16.md``): ``source.local_roots`` (:class:`LocalRoots`) is the
operator's list of local directories (``BRAIN_LOCAL_ROOTS``), carried on every ``Source``. A
connector that opens a local path taken from its configuration calls ``check`` on it before any
I/O, which raises :class:`LocalRootRefused` (fixed text) unless the path is canonical and equal to
or under an allowed root; the default (:func:`no_local_roots`) allows nothing. A connector never
constructs a :class:`LocalRoots` (architecture rule ``local-roots-construct``).

Rate limits (``docs/work/M12-20.md``): a limit on the source as a whole that ends a contract call
leaves it as a bare :class:`RateLimited`, with the seconds until a retry can work if the source
gives them. It is never turned into another error, an ``ExceptionGroup``,
:class:`PermissionUnknown`, :class:`ItemGone`, a shorter listing or a partial result, and it wins
over an earlier error that a read was only made to explain. Clean-up the call owes is still done
first. A limit on one part of the source that the others do not share (one host of a web crawl) is
not this error. The one exception is ``permissions_of`` below, whose answers each stand by
themselves.

Refused settings (``docs/work/M12-124.md``): a configuration that a connector refuses, by its form
or because it names something the source does not have, ends every call in
:class:`SettingsRefused`, with the name of the setting where the connector knows it. From
``permissions`` and ``permissions_of`` of a connector that answers their errors with
:class:`PermissionUnknown` it is a :class:`PermissionSettingsRefused`, which is both.

Refused sizes (``docs/work/M12-117.md``): ``ItemTooLarge`` may say in ``seen``
(:class:`SeenItem`) under which name the item was read: external id, path, revision, title and
link, all as the source gave them in the call that ends in the error; None says nothing. It is
content and goes into no message or log. ``CheckedConnector.fetch`` builds it again and drops one
that does not hold; from any other call there is none.

For a connector with ``still_gives``, path and revision settle the title and the link: at one path
and one revision an item has one title and one link, in a listing, a change and a ``fetch`` alike.
Only the part of a link that names a fixed version at the source may differ (kit rule
``ref-names``).

Still given (``docs/work/M12-99.md``): a connector may also have ``still_gives``
(:class:`StillGives`), which says of up to ``MAX_STILL_GIVES`` items whether the source still gives
them as they were read. One without it answers ``fetch`` from the source at the time of the call,
never from a copy (connector rule 22, ``docs/work/README.md``). ``PermissionEvidence.at_one_moment``
says that the evidence was true at one moment of its reading; unsaid it is False.

Links and histories (``docs/work/M12-106.md``): ``discover`` may give each item the link its
``fetch`` would give now (``DiscoveredItem.canonical_url``). A source whose links are pinned into
a history names it (``DiscoveredCollection.history``, and ``ChangeBatch.histories`` in every batch,
also one that goes on from a checkpoint): the history of the head the call works with, never a
younger one. The same name means that everything a link captured under it names is still in the
history; who cannot say that gives a new name, and a name once left never comes back.

Evidence for several items (``docs/work/M12-72.md``): a connector may also have ``permissions_of``
(:class:`GroupEvidence`), which gives for up to ``MAX_EVIDENCE_GROUP`` items what ``permissions``
gives for one. Beside a rate limit it returns the answers read before it, and the limit in
``EvidenceBatch.limit``; an item without an answer was not reached.

A variable holding a :class:`PermissionEvidence` is named ``evidence``.
"""

from __future__ import annotations

from brain.core.connector_errors import (
    FAILED_REASONS,
    MIRROR_FAILED_REASONS,
    REFUSED_REASONS,
    TOO_LARGE_REASONS,
    ConnectorError,
    ContractViolation,
    FetchFailed,
    FetchRefused,
    InvalidValue,
    ItemDenied,
    ItemGone,
    ItemTooLarge,
    KnownItemsUnavailable,
    LocalRootRefused,
    MirrorFailed,
    PermissionSettingsRefused,
    PermissionUnknown,
    RateLimited,
    RegistryError,
    ResponseTooLarge,
    SecretUnavailable,
    SeenItem,
    SettingsRefused,
)
from brain.core.connector_evidence import PermissionEvidence, check_namespaces
from brain.core.connector_evidence_group import (
    EVIDENCE_OUTCOMES,
    MAX_EVIDENCE_GROUP,
    EvidenceAnswer,
    EvidenceBatch,
)
from brain.core.connector_known import (
    MAX_KNOWN_LOOKUP,
    MAX_KNOWN_PAGE,
    KnownItem,
    KnownItems,
    evidence_digest,
)
from brain.core.connector_protocol import (
    Connector,
    ConnectorFactory,
    GroupEvidence,
    StillGives,
)
from brain.core.connector_registry import CheckedConnector, Registry, get, register
from brain.core.connector_registry import types as registered_types
from brain.core.connector_source import Source, SourceLimits
from brain.core.connector_still_gives import MAX_STILL_GIVES
from brain.core.connector_values import (
    Change,
    ChangeBatch,
    Checkpoint,
    DiscoveredCollection,
    DiscoveredItem,
    Discovery,
    FetchedItem,
    ItemRef,
)
from brain.core.fetch_client import Fetcher
from brain.core.fetch_header_policy import (
    MAX_HEADER_VALUE_BYTES,
    MAX_REQUEST_HEADERS,
    MAX_RESPONSE_HEADER_BYTES,
    MAX_RESPONSE_HEADERS,
)
from brain.core.fetch_values import (
    MAX_DNS_ADDRESSES,
    MAX_REQUEST_BODY,
    Credential,
    HttpResponse,
    PinnedTarget,
)
from brain.core.git_mirror import Mirror, MirrorStore
from brain.core.git_object_policy import MAX_CHANGES, MAX_TREE_ENTRIES
from brain.core.git_values import CommitInfo, TreeChange, TreeEntry
from brain.core.local_roots import LocalRoots, no_local_roots
from brain.core.principals import PUBLIC, InvalidPrincipal, Principal, parse_principal
from brain.core.secret_refs import Secret, SecretReader
from brain.core.text_policy import (
    MAX_CHECKPOINT_BYTES,
    MAX_KEY_BYTES,
    MAX_OWNER_BYTES,
    MAX_PATH_BYTES,
    MAX_REASON_BYTES,
    MAX_TITLE_BYTES,
    MAX_URL_BYTES,
    REFUSED_PREFIX,
    text_ok,
)

__all__ = [
    "EVIDENCE_OUTCOMES",
    "FAILED_REASONS",
    "MAX_CHANGES",
    "MAX_CHECKPOINT_BYTES",
    "MAX_DNS_ADDRESSES",
    "MAX_EVIDENCE_GROUP",
    "MAX_HEADER_VALUE_BYTES",
    "MAX_KEY_BYTES",
    "MAX_KNOWN_LOOKUP",
    "MAX_KNOWN_PAGE",
    "MAX_OWNER_BYTES",
    "MAX_PATH_BYTES",
    "MAX_REASON_BYTES",
    "MAX_REQUEST_BODY",
    "MAX_REQUEST_HEADERS",
    "MAX_RESPONSE_HEADERS",
    "MAX_RESPONSE_HEADER_BYTES",
    "MAX_STILL_GIVES",
    "MAX_TITLE_BYTES",
    "MAX_TREE_ENTRIES",
    "MAX_URL_BYTES",
    "MIRROR_FAILED_REASONS",
    "PUBLIC",
    "REFUSED_PREFIX",
    "REFUSED_REASONS",
    "TOO_LARGE_REASONS",
    "Change",
    "ChangeBatch",
    "CheckedConnector",
    "Checkpoint",
    "CommitInfo",
    "Connector",
    "ConnectorError",
    "ConnectorFactory",
    "ContractViolation",
    "Credential",
    "DiscoveredCollection",
    "DiscoveredItem",
    "Discovery",
    "EvidenceAnswer",
    "EvidenceBatch",
    "FetchFailed",
    "FetchRefused",
    "FetchedItem",
    "Fetcher",
    "GroupEvidence",
    "HttpResponse",
    "InvalidPrincipal",
    "InvalidValue",
    "ItemDenied",
    "ItemGone",
    "ItemRef",
    "ItemTooLarge",
    "KnownItem",
    "KnownItems",
    "KnownItemsUnavailable",
    "LocalRootRefused",
    "LocalRoots",
    "Mirror",
    "MirrorFailed",
    "MirrorStore",
    "PermissionEvidence",
    "PermissionSettingsRefused",
    "PermissionUnknown",
    "PinnedTarget",
    "Principal",
    "RateLimited",
    "Registry",
    "RegistryError",
    "ResponseTooLarge",
    "Secret",
    "SecretReader",
    "SecretUnavailable",
    "SeenItem",
    "SettingsRefused",
    "Source",
    "SourceLimits",
    "StillGives",
    "TreeChange",
    "TreeEntry",
    "check_namespaces",
    "evidence_digest",
    "get",
    "no_local_roots",
    "parse_principal",
    "register",
    "registered_types",
    "text_ok",
]
