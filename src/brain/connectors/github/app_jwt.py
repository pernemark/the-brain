"""The GitHub App's private key and its JWT signature (``docs/work/M05-5.md`` decisions 3 and 4).

The only module of the package that reveals a secret, and the only one that imports
``cryptography`` (only from ``cryptography.hazmat.primitives``). :func:`load_key` reads the
source's ``private_key_ref`` secret through the core's reader and loads it as a PEM private key
without a password. Accepted: an unencrypted RSA key (PKCS#1 or PKCS#8) of 2048 to 4096 bits with
public exponent 65537. Anything else is ``ConfigInvalid("private_key")``, raised ``from None``
and outside any ``except`` block, so no error is chained to one that could hold key material.
The revealed text is not kept; :class:`AppKey` holds the key object and shows nothing in its
``repr``.

:func:`sign_jwt` signs ``jwt_policy``'s signing input with RSASSA-PKCS1-v1_5 and SHA-256 and
wraps the JWT in ``Secret`` at once. It is never cached here.
"""

from __future__ import annotations

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from brain.connectors.github import jwt_policy
from brain.connectors.github.app_config_policy import PRIVATE_KEY_REF
from brain.connectors.github.rest_errors import ConfigInvalid
from brain.core.connector_api import Secret, Source

MIN_KEY_BITS = 2048
MAX_KEY_BITS = 4096
PUBLIC_EXPONENT = 65537


class AppKey:
    """A loaded, checked App private key. ``repr`` and ``str`` are fixed; it cannot be pickled."""

    __slots__ = ("_key",)

    def __init__(self, key: rsa.RSAPrivateKey) -> None:
        self._key = key

    def sign(self, data: bytes) -> bytes:
        return self._key.sign(data, padding.PKCS1v15(), hashes.SHA256())

    def __repr__(self) -> str:
        return "<AppKey>"

    def __str__(self) -> str:
        return self.__repr__()

    def __reduce__(self) -> str | tuple[object, ...]:
        raise TypeError("an AppKey cannot be pickled")


def _checked(data: bytes) -> rsa.RSAPrivateKey | None:
    """The RSA key in ``data`` when it is accepted (module docstring), else None."""
    try:
        key = serialization.load_pem_private_key(data, password=None)
    except Exception:  # every refusal of the library: no key
        return None
    if not isinstance(key, rsa.RSAPrivateKey):
        return None
    if not MIN_KEY_BITS <= key.key_size <= MAX_KEY_BITS:
        return None
    if key.private_numbers().public_numbers.e != PUBLIC_EXPONENT:
        return None
    return key


def load_key(source: Source) -> AppKey:
    """The App private key named by the source's ``private_key_ref``. ``SecretUnavailable`` from
    the reader propagates unchanged; a key that is not accepted is ``ConfigInvalid``."""
    key = _checked(source.secret(PRIVATE_KEY_REF).reveal().encode("utf-8"))
    if key is None:
        raise ConfigInvalid("private_key") from None
    return AppKey(key)


def sign_jwt(key: AppKey, now: float, app_id: int) -> Secret:
    """A new App JWT for ``app_id``, signed at ``now``, as a ``Secret``."""
    signed = jwt_policy.signing_input(now, app_id)
    return Secret(jwt_policy.assemble(signed, key.sign(signed)))
