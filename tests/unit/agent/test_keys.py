import hashlib
import re
import ssl
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from panoptes.agent.keys import fingerprint, load_or_create_identity
from panoptes.errors import StartupError


def test_an_identity_is_made_once_and_reused(tmp_path: Path) -> None:
    key_path, cert_path = load_or_create_identity(tmp_path)
    assert (key_path, cert_path) == (tmp_path / "agent.key", tmp_path / "agent.crt")
    key, cert = key_path.read_bytes(), cert_path.read_bytes()
    assert load_or_create_identity(tmp_path) == (key_path, cert_path)
    assert (key_path.read_bytes(), cert_path.read_bytes()) == (key, cert)


def test_the_key_is_readable_by_its_owner_only(tmp_path: Path) -> None:
    key_path, cert_path = load_or_create_identity(tmp_path)
    assert key_path.stat().st_mode & 0o777 == 0o600
    assert cert_path.stat().st_mode & 0o077 in (0o044, 0o000, 0o004, 0o040)


def test_the_certificate_is_the_fixed_kind(tmp_path: Path) -> None:
    key_path, cert_path = load_or_create_identity(tmp_path)
    cert = x509.load_pem_x509_certificate(cert_path.read_bytes())
    key = serialization.load_pem_private_key(key_path.read_bytes(), password=None)
    assert isinstance(key, ec.EllipticCurvePrivateKey) and key.curve.name == "secp256r1"
    assert cert.public_key() == key.public_key()
    assert cert.subject == cert.issuer
    assert cert.subject.get_attributes_for_oid(NameOID.COMMON_NAME)[0].value == "panoptes-agent"
    with pytest.raises(x509.ExtensionNotFound):
        cert.extensions.get_extension_for_class(x509.SubjectAlternativeName)
    now = datetime.now(UTC)
    assert cert.not_valid_before_utc <= now
    assert cert.not_valid_after_utc - cert.not_valid_before_utc >= timedelta(days=36_524)
    # Python's TLS loads it as the server's identity.
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert_path, key_path)


def test_fingerprint(tmp_path: Path) -> None:
    _, cert_path = load_or_create_identity(tmp_path)
    pem = cert_path.read_text()
    printed = fingerprint(pem)
    assert re.fullmatch(r"SHA256:[0-9A-F]{2}(:[0-9A-F]{2}){31}", printed)
    der = x509.load_pem_x509_certificate(pem.encode()).public_bytes(serialization.Encoding.DER)
    digest = hashlib.sha256(der).hexdigest().upper()
    assert printed.removeprefix("SHA256:").replace(":", "") == digest


def test_each_agent_has_its_own_identity(tmp_path: Path) -> None:
    _, first = load_or_create_identity(tmp_path / "one")
    _, second = load_or_create_identity(tmp_path / "two")
    assert fingerprint(first.read_text()) != fingerprint(second.read_text())


@pytest.mark.parametrize("kept", ["agent.key", "agent.crt"])
def test_half_an_identity_is_refused_rather_than_replaced(tmp_path: Path, kept: str) -> None:
    key_path, cert_path = load_or_create_identity(tmp_path)
    for path in (key_path, cert_path):
        if path.name != kept:
            path.unlink()
    with pytest.raises(StartupError, match=r"agent\.key and agent\.crt"):
        load_or_create_identity(tmp_path)


def test_an_unreadable_identity_is_refused(tmp_path: Path) -> None:
    key_path, _ = load_or_create_identity(tmp_path)
    key_path.write_text("not a key")
    with pytest.raises(StartupError, match="cannot be read"):
        load_or_create_identity(tmp_path)


def test_a_key_that_does_not_match_its_certificate_is_refused(tmp_path: Path) -> None:
    key_path, _ = load_or_create_identity(tmp_path / "one")
    other_key, _ = load_or_create_identity(tmp_path / "two")
    key_path.write_bytes(other_key.read_bytes())
    with pytest.raises(StartupError, match="do not belong together"):
        load_or_create_identity(tmp_path / "one")


def test_an_unwritable_data_directory_is_said_plainly(tmp_path: Path) -> None:
    blocked = tmp_path / "file"
    blocked.write_text("")
    with pytest.raises(StartupError, match="cannot keep its key"):
        load_or_create_identity(blocked)
