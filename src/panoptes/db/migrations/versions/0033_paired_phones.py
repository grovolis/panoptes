"""paired phones: a channel of kind `iphone` belongs to the grant of the app that paired it

Revision ID: 0033
Revises: 0032
Create Date: 2026-12-08
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0033"
down_revision: str | None = "0032"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Revoking the grant removes its phone in the same transaction; a restore, which deletes the
    # grants, takes the phones with them.
    # Rebuilt by batch mode, which must keep ids from ever being reused.
    with op.batch_alter_table("channels", table_kwargs={"sqlite_autoincrement": True}) as batch:
        batch.add_column(sa.Column("grant_id", sa.Integer(), nullable=True))
        batch.create_foreign_key(
            "fk_channels_grant_id_grants", "grants", ["grant_id"], ["id"], ondelete="CASCADE"
        )
    op.create_index("ix_channels_grant_id", "channels", ["grant_id"])


def downgrade() -> None:
    # Lost: the paired phones, which the version before cannot send to.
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
