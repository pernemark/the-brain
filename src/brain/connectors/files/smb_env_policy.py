"""The NTLM environment rule (pure; ``docs/work/M04-20.md`` decision 19).

``pyspnego`` reads its NTLM settings from the process environment on every context, and applies
``PYSPNEGO_LOG_CFG`` as a logging configuration when it is imported. So, on every SMB contract call
and before either library is imported or any socket is opened, the backend gives
:func:`refusal` the process environment and refuses the call when:

- ``LM_COMPAT_LEVEL`` is set to anything but exactly ``3``, ``4`` or ``5`` (for an initiator the
  three behave the same: NTLMv2 only, no LM key; lower levels send LM or NTLMv1 responses);
- ``NTLM_ALLOW_WEAK_KEYS`` is set to anything but ``0`` (40- and 56-bit keys);
- ``PYSPNEGO_LOG_CFG`` is set at all.

The refusal names the variable, never its value. Nothing here changes the environment. The
libraries also read ``NETBIOS_COMPUTER_NAME`` (the workstation name sent in ``AUTHENTICATE``) and
``SMB_EXPERIMENTAL_TRANSPORT_RECEIVE_TIMEOUT``; neither weakens authentication or the receive
guard, so neither is refused.
"""

from __future__ import annotations

from collections.abc import Mapping

LM_COMPAT_LEVEL = "LM_COMPAT_LEVEL"
NTLM_ALLOW_WEAK_KEYS = "NTLM_ALLOW_WEAK_KEYS"
PYSPNEGO_LOG_CFG = "PYSPNEGO_LOG_CFG"
LM_COMPAT_ACCEPTED = frozenset({"3", "4", "5"})


def refusal(environment: Mapping[str, str]) -> str | None:
    """The name of the first variable that refuses the call, or ``None``."""
    level = environment.get(LM_COMPAT_LEVEL)
    if level is not None and level not in LM_COMPAT_ACCEPTED:
        return LM_COMPAT_LEVEL
    weak = environment.get(NTLM_ALLOW_WEAK_KEYS)
    if weak is not None and weak != "0":
        return NTLM_ALLOW_WEAK_KEYS
    if PYSPNEGO_LOG_CFG in environment:
        return PYSPNEGO_LOG_CFG
    return None
