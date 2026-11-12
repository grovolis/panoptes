"""issues keep a verdict and a severity, streams a pin, and model calls are recorded

Revision ID: 0008
Revises: 0007
Create Date: 2026-11-12
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0008"
down_revision: str | None = "0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_RUN_COUNTS = ("triaged", "model_cost_micro", "digest_items", "alerts")


def upgrade() -> None:
    op.add_column("issues", sa.Column("severity", sa.Text()))
    op.add_column("issues", sa.Column("verdict", sa.JSON()))
    op.add_column("issues", sa.Column("triaged_ms", sa.BigInteger()))
    op.add_column("streams", sa.Column("pin", sa.Text()))
    op.add_column("issue_samples", sa.Column("context", sa.JSON()))
    for name in _RUN_COUNTS:
        op.add_column("runs", sa.Column(name, sa.Integer(), nullable=False, server_default="0"))
    op.create_table(
        "model_calls",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("at_ms", sa.BigInteger(), nullable=False),
        sa.Column("job", sa.Text(), nullable=False),
        sa.Column("preset", sa.Text(), nullable=False),
        sa.Column("model", sa.Text(), nullable=False),
        sa.Column("run_id", sa.Integer()),
        sa.Column("stream_id", sa.Integer(), sa.ForeignKey("streams.id", ondelete="SET NULL")),
        sa.Column("outcome", sa.Text(), nullable=False),
        sa.Column("input_tokens", sa.Integer(), nullable=False),
        sa.Column("output_tokens", sa.Integer(), nullable=False),
        sa.Column("cache_read_tokens", sa.Integer(), nullable=False),
        sa.Column("cache_write_tokens", sa.Integer(), nullable=False),
        sa.Column("cost_micro", sa.Integer(), nullable=False),
        sa.Column("cost_source", sa.Text(), nullable=False),
        sa.Column("request_body", sa.Text()),
        sqlite_autoincrement=True,
    )
    op.create_index("ix_model_calls_at_ms", "model_calls", ["at_ms"])
    op.create_index("ix_model_calls_stream_id", "model_calls", ["stream_id"])
    op.create_table(
        "spend_events",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("month", sa.Text(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("cap_micro", sa.Integer(), nullable=False),
        sa.Column("at_ms", sa.BigInteger(), nullable=False),
        sa.Column("spent_micro", sa.Integer(), nullable=False),
        sa.UniqueConstraint(
            "month", "kind", "cap_micro", name="uq_spend_events_month_kind_cap_micro"
        ),
        sqlite_autoincrement=True,
    )
    op.create_table(
        "placeholders",
        sa.Column("kind", sa.Text(), primary_key=True),
        sa.Column("value", sa.Text(), primary_key=True),
        sa.Column("number", sa.Integer(), nullable=False),
        sa.UniqueConstraint("kind", "number", name="uq_placeholders_kind_number"),
    )


def downgrade() -> None:
    op.drop_table("placeholders")
    op.drop_table("spend_events")
    op.drop_index("ix_model_calls_stream_id", "model_calls")
    op.drop_index("ix_model_calls_at_ms", "model_calls")
    op.drop_table("model_calls")
    for name in reversed(_RUN_COUNTS):
        op.drop_column("runs", name)
    op.drop_column("issue_samples", "context")
    op.drop_column("streams", "pin")
    op.drop_column("issues", "triaged_ms")
    op.drop_column("issues", "verdict")
    op.drop_column("issues", "severity")
