"""no paired phones: the owner scope and the phones bound to its grants are gone

Revision ID: 0034
Revises: 0033
Create Date: 2026-12-09
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0034"
down_revision: str | None = "0033"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # A grant holding the scope ends as a revocation would end it: its waiting proposals expire
    # and its tokens go. The scope is taken out of what is kept as well, since a grant is read
    # back scope by scope and one the hub no longer knows would fail every read of the list.
    op.execute(
        "UPDATE suggestions SET status = 'expired', revision = revision + 1,"
        " decided_ms = CAST(strftime('%s', 'now') AS INTEGER) * 1000"
        " WHERE status = 'open' AND grant_id IN (SELECT id FROM grants WHERE revoked_ms IS NULL"
        " AND EXISTS (SELECT 1 FROM json_each(grants.scopes) WHERE value = 'owner'))"
    )
    op.execute(
        "DELETE FROM grant_tokens WHERE grant_id IN (SELECT id FROM grants"
        " WHERE EXISTS (SELECT 1 FROM json_each(grants.scopes) WHERE value = 'owner'))"
    )
    op.execute(
        "UPDATE grants SET"
        " revoked_ms = coalesce(revoked_ms, CAST(strftime('%s', 'now') AS INTEGER) * 1000),"
        " scopes = (SELECT json_group_array(value) FROM json_each(grants.scopes)"
        " WHERE value != 'owner')"
        " WHERE EXISTS (SELECT 1 FROM json_each(grants.scopes) WHERE value = 'owner')"
    )
    op.execute(
        "DELETE FROM oauth_codes"
        " WHERE EXISTS (SELECT 1 FROM json_each(oauth_codes.scopes) WHERE value = 'owner')"
    )

    op.execute(
        "DELETE FROM secrets WHERE name IN"
        " (SELECT 'channel_url.' || id FROM channels WHERE kind = 'iphone')"
    )
    op.execute("DELETE FROM channels WHERE kind = 'iphone'")
    op.drop_index("ix_channels_grant_id", table_name="channels")
    # Rebuilt by batch mode, which must keep ids from ever being reused.
    with op.batch_alter_table("channels", table_kwargs={"sqlite_autoincrement": True}) as batch:
        batch.drop_constraint("fk_channels_grant_id_grants", type_="foreignkey")
        batch.drop_column("grant_id")


def downgrade() -> None:
    # The column comes back empty: no phone, grant or scope removed above can be brought back.
    with op.batch_alter_table("channels", table_kwargs={"sqlite_autoincrement": True}) as batch:
        batch.add_column(sa.Column("grant_id", sa.Integer(), nullable=True))
        batch.create_foreign_key(
            "fk_channels_grant_id_grants", "grants", ["grant_id"], ["id"], ondelete="CASCADE"
        )
    op.create_index("ix_channels_grant_id", "channels", ["grant_id"])
