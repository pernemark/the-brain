"""Which calculation a backend's access facts go to (pure; ``docs/work/M04-20.md`` decision 8).

The dispatch is on the exact type of the facts and on the configured backend together: an
``ItemAccess`` from a ``local`` source goes to ``access_calc`` (M04-7, unchanged), an
``NtItemAccess`` from an ``smb`` source to ``nt_calc`` (decisions 10 to 12). Anything else (a
subclass, the other variant, a variant the configuration does not expect, or an SMB access whose
node count is not the share root, the ``share_path`` directories and the item's path) is unknown
evidence.

:func:`root_trusted` is the root guard's rule (M04-8 decision 6): a local root's mount must be
trusted (``access_calc.root_trusted``); an SMB root is trusted when every node is a directory and
the share root's descriptor parses. The POSIX mount-type rule does not apply to SMB.
"""

from __future__ import annotations

from brain.connectors.files import access_calc, nt_calc, sd_calc
from brain.connectors.files.backend import ItemAccess, NtItemAccess
from brain.connectors.files.config_policy import ShareConfig


def evidence(access: object, config: ShareConfig, names: int) -> frozenset[str] | None:
    """The principals of the file reached by ``names`` raw names, or ``None`` (unknown)."""
    host = config.principal_host
    if host is None:
        return None
    if type(access) is ItemAccess and config.smb is None:
        return access_calc.evidence(access, host, names + 1)
    if type(access) is NtItemAccess and config.smb is not None:
        if len(access.nodes) != 1 + len(config.smb.share_path) + names:
            return None
        nodes = [(node.kind, node.descriptor) for node in access.nodes]
        return nt_calc.evidence(nodes, host, config.smb.share_access)
    return None


def root_trusted(access: object) -> bool:
    if type(access) is ItemAccess:
        return access_calc.root_trusted(access)
    if type(access) is NtItemAccess:
        nodes = access.nodes
        if not nodes or any(node.kind != "directory" for node in nodes):
            return False
        return sd_calc.parse(nodes[0].descriptor) is not None
    return False
