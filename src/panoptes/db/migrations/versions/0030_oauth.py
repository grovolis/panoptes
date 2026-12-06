"""oauth: the clients the owner makes for connectors, and authorisation codes

Revision ID: 0030
Revises: 0029
Create Date: 2026-12-06
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0030"
down_revision: str | None = "0029"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "oauth_clients",
        sa.Column("client_id", sa.Text(), primary_key=True),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("redirect_uris", sa.JSON(), nullable=False),
        sa.Column("created_ms", sa.BigInteger(), nullable=False),
        sa.Column("last_used_ms", sa.BigInteger()),
    )
    op.create_table(
        "oauth_codes",
        sa.Column("hash", sa.Text(), primary_key=True),
        sa.Column("client_id", sa.Text(), nullable=False),
        sa.Column("redirect_uri", sa.Text(), nullable=False),
        sa.Column("challenge", sa.Text(), nullable=False),
        sa.Column("resource", sa.Text(), nullable=False),
        sa.Column("listener", sa.Text(), nullable=False),
        sa.Column("scopes", sa.JSON(), nullable=False),
        sa.Column("privacy", sa.Text(), nullable=False),
        sa.Column("grant_id", sa.Integer(), sa.ForeignKey("grants.id", ondelete="SET NULL")),
        sa.Column("created_ms", sa.BigInteger(), nullable=False),
        sa.Column("expires_ms", sa.BigInteger(), nullable=False),
        sa.Column("consumed_ms", sa.BigInteger()),
    )
    op.create_index("ix_oauth_codes_client_id", "oauth_codes", ["client_id"])
    op.create_index("ix_oauth_codes_expires_ms", "oauth_codes", ["expires_ms"])
    op.create_index("ix_oauth_codes_grant_id", "oauth_codes", ["grant_id"])


def downgrade() -> None:
    # Lost: the connector clients and every code. The version before checks no client, so a grant
    # made through one would go on letting its program in with nothing left to say whose it is:
    # each is ended, its tokens deleted and its waiting proposals expired, as a revocation would.
    op.execute(
        "UPDATE suggestions SET status = 'expired', revision = revision + 1,"
        " decided_ms = CAST(strftime('%s', 'now') AS INTEGER) * 1000"
        " WHERE status = 'open' AND grant_id IN"
        " (SELECT id FROM grants WHERE client_id IS NOT NULL AND revoked_ms IS NULL)"
    )
    op.execute(
        "UPDATE grants SET revoked_ms = CAST(strftime('%s', 'now') AS INTEGER) * 1000"
        " WHERE client_id IS NOT NULL AND revoked_ms IS NULL"
    )
    op.execute(
        "DELETE FROM grant_tokens WHERE grant_id IN"
        " (SELECT id FROM grants WHERE client_id IS NOT NULL)"
    )
    op.drop_index("ix_oauth_codes_grant_id", table_name="oauth_codes")
    op.drop_index("ix_oauth_codes_expires_ms", table_name="oauth_codes")
    op.drop_index("ix_oauth_codes_client_id", table_name="oauth_codes")
    op.drop_table("oauth_codes")
    op.drop_table("oauth_clients")
