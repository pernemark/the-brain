"""The reason a failed Git process gets, from a fixed table of stderr markers (pure; M05-7 10).

:func:`reason_of` reads at most the bounded stderr the runner kept and answers one of
``("fetch", "tls" | "connect" | "timeout")`` or ``("mirror", <MirrorFailed reason>)``. The first
matching row wins; no marker gives ``("mirror", "git")``. Nothing of stderr is returned or kept:
the caller drops it once the reason is chosen.
"""

from __future__ import annotations

Reason = tuple[str, str]

# Markers of curl's and Git's messages (C locale), most specific first.
MARKERS: tuple[tuple[bytes, Reason], ...] = (
    (b"SSL certificate problem", ("fetch", "tls")),
    (b"SSL: no alternative certificate subject name", ("fetch", "tls")),
    (b"SSL: certificate subject name", ("fetch", "tls")),
    (b"server certificate verification failed", ("fetch", "tls")),  # curl with GnuTLS, older
    (b"server verification failed", ("fetch", "tls")),  # curl with GnuTLS, newer
    (b"certificate signer not trusted", ("fetch", "tls")),
    (b"SSL certificate OpenSSL verify result", ("fetch", "tls")),
    (b"certificate verify failed", ("fetch", "tls")),
    (b"unable to get local issuer certificate", ("fetch", "tls")),
    (b"gnutls_handshake() failed", ("fetch", "tls")),
    (b"OpenSSL SSL_connect", ("fetch", "tls")),
    (b"SSL_ERROR", ("fetch", "tls")),
    (b"TLS connect error", ("fetch", "tls")),
    (b"Operation timed out", ("fetch", "timeout")),
    (b"Connection timed out", ("fetch", "timeout")),
    (b"Failed to connect to", ("fetch", "connect")),
    (b"Couldn't connect to server", ("fetch", "connect")),
    (b"Connection refused", ("fetch", "connect")),
    (b"Could not resolve host", ("fetch", "connect")),
    (b"Empty reply from server", ("fetch", "connect")),
    (b"The requested URL returned error: 401", ("mirror", "denied")),
    (b"The requested URL returned error: 403", ("mirror", "denied")),
    (b"Authentication failed", ("mirror", "denied")),
    (b"could not read Username", ("mirror", "denied")),
    (b"could not read Password", ("mirror", "denied")),
    (b"The requested URL returned error: 404", ("mirror", "not_found")),
    (b"Repository not found", ("mirror", "not_found")),
    (b"fsck error", ("mirror", "integrity")),
    (b"object fails fsck", ("mirror", "integrity")),
    (b"did not send all necessary objects", ("mirror", "integrity")),
    (b"index-pack failed", ("mirror", "integrity")),
    (b"bad object", ("mirror", "integrity")),
    (b"is corrupt", ("mirror", "integrity")),
    (b"missing blob", ("mirror", "integrity")),
    (b"missing tree", ("mirror", "integrity")),
    (b"missing commit", ("mirror", "integrity")),
    (b"cannot lock ref", ("mirror", "git")),
)
DEFAULT: Reason = ("mirror", "git")


def reason_of(stderr: bytes) -> Reason:
    """The reason of the first marker found in ``stderr``, else :data:`DEFAULT`."""
    for marker, reason in MARKERS:
        if marker in stderr:
            return reason
    return DEFAULT
