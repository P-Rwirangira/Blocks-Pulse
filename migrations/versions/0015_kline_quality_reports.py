"""Store Binance kline quality assessment reports."""

import sqlalchemy as sa
from alembic import op

revision = "0015_kline_quality_reports"
down_revision = "0014_collection_cursors_quarantine"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "kline_quality_reports",
        sa.Column("report_id", sa.String(64), primary_key=True),
        sa.Column("symbol", sa.String(30), nullable=False),
        sa.Column("interval", sa.String(10), nullable=False),
        sa.Column("checked_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expected_count", sa.Integer(), nullable=False),
        sa.Column("present_count", sa.Integer(), nullable=False),
        sa.Column("missing_count", sa.Integer(), nullable=False),
        sa.Column("gap_count", sa.Integer(), nullable=False),
        sa.Column("stale", sa.Boolean(), nullable=False),
        sa.Column("invalid_ohlc_count", sa.Integer(), nullable=False),
        sa.Column("issues", sa.JSON(), nullable=False),
        if_not_exists=True,
    )
    for name in ("symbol", "interval", "checked_at"):
        op.create_index(
            f"ix_kline_quality_reports_{name}",
            "kline_quality_reports",
            [name],
            if_not_exists=True,
        )


def downgrade() -> None:
    for name in ("checked_at", "interval", "symbol"):
        op.drop_index(f"ix_kline_quality_reports_{name}", table_name="kline_quality_reports")
    op.drop_table("kline_quality_reports")
