"""The agent's TLS identity, made on first start and kept in its data directory.

The hub pins the certificate when the host is added, so the identity must outlive restarts and
upgrades: a new one would make the host unreachable until its fingerprint is checked again.
"""

import contextlib
import hashlib
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from panoptes.errors import StartupError

KEY_FILE = "agent.key"
CERT_FILE = "agent.crt"
COMMON_NAME = "panoptes-agent"
VALID_FOR = timedelta(days=36_525)


def load_or_create_identity(data_dir: Path) -> tuple[Path, Path]:
    key_path, cert_path = data_dir / KEY_FILE, data_dir / CERT_FILE
    try:
        data_dir.mkdir(parents=True, exist_ok=True)
        present = key_path.exists(), cert_path.exists()
        if present == (False, False):
            _create(key_path, cert_path)
        elif present != (True, True):
            # Making a new pair here would quietly replace what the hub pinned.
            raise StartupError(
                f"Only one of {KEY_FILE} and {CERT_FILE} is in {data_dir}; remove the other to "
                "make a new identity, then check the agent's fingerprint again on the hub."
            )
        _check(key_path, cert_path)
    except OSError as error:
        raise StartupError(
            f"The agent cannot keep its key in {data_dir} ({error.strerror or type(error).__name__}"
            "). Mount a volume its user can write to at that path."
        ) from None
    return key_path, cert_path


def fingerprint(cert_pem: str) -> str:
    der = x509.load_pem_x509_certificate(cert_pem.encode("ascii")).public_bytes(
        serialization.Encoding.DER
    )
    digest = hashlib.sha256(der).hexdigest().upper()
    return "SHA256:" + ":".join(digest[i : i + 2] for i in range(0, len(digest), 2))


def _create(key_path: Path, cert_path: Path) -> None:
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, COMMON_NAME)])
    now = datetime.now(UTC)
    public = key.public_key()
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(public)
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + VALID_FOR)
        # Without these, a client in OpenSSL's strict mode, Python's default since 3.13, refuses
        # the certificate even when it trusts exactly it.
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=False,
                crl_sign=False,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(public), critical=False)
        .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(public), critical=False)
        .sign(key, hashes.SHA256())
    )
    key_pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    # The certificate last, so that an agent stopped half-way leaves only a key, which the next
    # start refuses rather than pairing a certificate with a key it was not made for.
    _write(key_path, key_pem, 0o600)
    _write(cert_path, cert.public_bytes(serialization.Encoding.PEM), 0o644)


def _write(path: Path, data: bytes, mode: int) -> None:
    partial = path.with_name(path.name + ".partial")
    with contextlib.suppress(FileNotFoundError):
        partial.unlink()
    descriptor = os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
    with os.fdopen(descriptor, "wb") as file:
        file.write(data)
        file.flush()
        os.fsync(file.fileno())
    os.chmod(partial, mode)
    os.replace(partial, path)


def _check(key_path: Path, cert_path: Path) -> None:
    try:
        key = serialization.load_pem_private_key(key_path.read_bytes(), password=None)
        cert = x509.load_pem_x509_certificate(cert_path.read_bytes())
    except ValueError, TypeError:
        raise StartupError(
            f"The agent's {KEY_FILE} or {CERT_FILE} in {key_path.parent} cannot be read; remove "
            "both to make a new identity, then check the agent's fingerprint again on the hub."
        ) from None
    if cert.public_key() != key.public_key():
        raise StartupError(
            f"The agent's {KEY_FILE} and {CERT_FILE} in {key_path.parent} do not belong together; "
            "remove both to make a new identity, then check the agent's fingerprint again on the "
            "hub."
        )
