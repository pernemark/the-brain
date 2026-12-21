"""The stderr markers of ``git_errors_policy`` (M05-7 10). Messages are synthetic, in the shape
curl and Git print them; hosts use ``.test``."""

from __future__ import annotations

import pytest

from brain.core.git_errors_policy import DEFAULT, reason_of

ACCESS = b"fatal: unable to access 'https://git.test/repo.git/': "


@pytest.mark.parametrize(
    "message",
    [
        # curl with GnuTLS, older and newer wording, for an untrusted issuer.
        b"server certificate verification failed. CAfile: /x/bundle.pem CRLfile: none",
        b"server verification failed: certificate signer not trusted. "
        b"(CAfile: /x/bundle.pem CRLfile: none)",
        # curl with OpenSSL, older and newer wording.
        b"SSL certificate problem: unable to get local issuer certificate",
        b"SSL certificate OpenSSL verify result: unable to get local issuer certificate (20)",
        # The wrong host name.
        b"SSL: certificate subject name () does not match target host name 'git.test'",
        b"SSL: no alternative certificate subject name matches target host name 'git.test'",
    ],
)
def test_tls_failures_are_tls(message: bytes) -> None:
    assert reason_of(ACCESS + message + b"\n") == ("fetch", "tls")


def test_unknown_is_the_default() -> None:
    assert reason_of(ACCESS + b"something new\n") == DEFAULT == ("mirror", "git")
    assert reason_of(b"") == DEFAULT
