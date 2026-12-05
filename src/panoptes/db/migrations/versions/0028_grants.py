"""grants: what programs may do through /mcp, their tokens as hashes, and the record of it

Revision ID: 0028
Revises: 0027
Create Date: 2026-12-05
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0028"
down_revision: str | None = "0027"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "grants",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("client_id", sa.Text()),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("scopes", sa.JSON(), nullable=False),
        sa.Column("privacy", sa.Text(), nullable=False),
        sa.Column("audience", sa.Text(), nullable=False),
        sa.Column("created_ms", sa.BigInteger(), nullable=False),
        sa.Column("last_used_ms", sa.BigInteger()),
        sa.Column("last_address", sa.Text()),
        sa.Column("expires_ms", sa.BigInteger(), nullable=False),
        sa.Column("idle_expires_ms", sa.BigInteger()),
        sa.Column("revoked_ms", sa.BigInteger()),
        sqlite_autoincrement=True,
    )
    op.create_table(
        "grant_tokens",
        sa.Column("hash", sa.Text(), primary_key=True),
        sa.Column(
            "grant_id",
            sa.Integer(),
            sa.ForeignKey("grants.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("type", sa.Text(), nullable=False),
        sa.Column("family", sa.Text()),
        sa.Column("expires_ms", sa.BigInteger(), nullable=False),
        sa.Column("spent_ms", sa.BigInteger()),
    )
    op.create_index("ix_grant_tokens_grant_id", "grant_tokens", ["grant_id"])
    op.create_table(
        "mcp_audit",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("grant_id", sa.Integer(), sa.ForeignKey("grants.id", ondelete="SET NULL")),
        sa.Column("tool", sa.Text(), nullable=False),
        sa.Column("target", sa.Text()),
        sa.Column("result_bytes", sa.Integer()),
        sa.Column("outcome", sa.Text(), nullable=False),
        sa.Column("error_code", sa.Text()),
        sa.Column("at_ms", sa.BigInteger(), nullable=False),
        sqlite_autoincrement=True,
    )
    op.create_index("ix_mcp_audit_grant_id_at_ms", "mcp_audit", ["grant_id", "at_ms"])
    op.create_index("ix_mcp_audit_at_ms", "mcp_audit", ["at_ms"])
    # Alembic adds a column's foreign key to an SQLite table only by copying the table, which
    # SQLite does not need for a column whose default is null.
    op.execute(
        "ALTER TABLE suggestions ADD COLUMN grant_id INTEGER"
        " REFERENCES grants (id) ON DELETE SET NULL"
    )
    op.create_index("ix_suggestions_grant_id", "suggestions", ["grant_id"])


def downgrade() -> None:
    # Lost: every grant with its tokens, so every program is signed out, and the record of what
    # they did. A suggestion an assistant proposed stays, as one no grant made.
    op.drop_index("ix_suggestions_grant_id", table_name="suggestions")
    # A plain DROP COLUMN, which SQLite allows only because the key was declared inline above.
    op.drop_column("suggestions", "grant_id")
    op.drop_index("ix_mcp_audit_at_ms", table_name="mcp_audit")
    op.drop_index("ix_mcp_audit_grant_id_at_ms", table_name="mcp_audit")
    op.drop_table("mcp_audit")
    op.drop_index("ix_grant_tokens_grant_id", table_name="grant_tokens")
    op.drop_table("grant_tokens")
    op.drop_table("grants")
