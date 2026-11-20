"""Store Binance collection watermarks and quarantined kline rows."""

import sqlalchemy as sa
from alembic import op

revision = "0014_collection_cursors_quarantine"
down_revision = "0013_binance_klines"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "collection_cursors",
        sa.Column("symbol", sa.String(30), primary_key=True),
        sa.Column("interval", sa.String(10), primary_key=True),
        sa.Column("watermark_open_time", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        if_not_exists=True,
    )
    op.create_table(
        "quarantined_klines",
        sa.Column("quarantine_id", sa.String(64), primary_key=True),
        sa.Column("symbol", sa.String(30), nullable=False),
        sa.Column("interval", sa.String(10), nullable=False),
        sa.Column("reason", sa.String(40), nullable=False),
        sa.Column("raw_payload", sa.JSON(), nullable=False),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
        if_not_exists=True,
    )
    for name in ("symbol", "interval", "reason", "received_at"):
        op.create_index(
            f"ix_quarantined_klines_{name}",
            "quarantined_klines",
            [name],
            if_not_exists=True,
        )


def downgrade() -> None:
    for name in ("received_at", "reason", "interval", "symbol"):
        op.drop_index(f"ix_quarantined_klines_{name}", table_name="quarantined_klines")
    op.drop_table("quarantined_klines")
    op.drop_table("collection_cursors")
