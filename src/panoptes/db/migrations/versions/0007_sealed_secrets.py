"""secrets are sealed at rest, the authenticator's secret among them

Revision ID: 0007
Revises: 0006
Create Date: 2026-11-12

The sealed format is copied here rather than imported, so that this migration keeps doing what it
did whatever the application's code later becomes.
"""

import base64
import os
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import context, op
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

revision: str = "0007"
down_revision: str | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TOTP_PURPOSE = "account.totp_secret"
_CHECK_KEY = "secrets.check"

_account = sa.table("account", sa.column("id", sa.Integer), sa.column("totp_secret", sa.Text))
_settings = sa.table("settings", sa.column("key", sa.Text), sa.column("value", sa.JSON))


def _aead() -> AESGCM:
    key = context.config.attributes.get("secret_key")
    if not isinstance(key, bytes) or len(key) != 32:
        raise RuntimeError("Migration 0007 needs the 32-byte secret key.")
    return AESGCM(key)


def _seal(aead: AESGCM, plaintext: str, purpose: str) -> str:
    nonce = os.urandom(12)
    sealed = aead.encrypt(nonce, plaintext.encode(), purpose.encode())
    return "v1." + base64.urlsafe_b64encode(nonce + sealed).decode()


def _open(aead: AESGCM, sealed: str, purpose: str) -> str:
    raw = base64.urlsafe_b64decode(sealed.removeprefix("v1.").encode())
    return aead.decrypt(raw[:12], raw[12:], purpose.encode()).decode()


def upgrade() -> None:
    aead = _aead()
    bind = op.get_bind()
    # The plaintext's old bytes are overwritten rather than left in a freed part of the file.
    bind.exec_driver_sql("PRAGMA secure_delete = ON")
    op.create_table(
        "secrets",
        sa.Column("name", sa.Text(), primary_key=True),
        sa.Column("value", sa.Text(), nullable=False),
        sa.Column("updated_ms", sa.BigInteger(), nullable=False),
    )
    for row_id, secret in bind.execute(sa.select(_account.c.id, _account.c.totp_secret)).all():
        bind.execute(
            _account.update()
            .where(_account.c.id == row_id)
            .values(totp_secret=_seal(aead, secret, _TOTP_PURPOSE))
        )
    bind.execute(_settings.insert().values(key=_CHECK_KEY, value=_seal(aead, "panoptes", "check")))


def downgrade() -> None:
    aead = _aead()
    bind = op.get_bind()
    for row_id, sealed in bind.execute(sa.select(_account.c.id, _account.c.totp_secret)).all():
        bind.execute(
            _account.update()
            .where(_account.c.id == row_id)
            .values(totp_secret=_open(aead, sealed, _TOTP_PURPOSE))
        )
    bind.execute(_settings.delete().where(_settings.c.key == _CHECK_KEY))
    op.drop_table("secrets")
