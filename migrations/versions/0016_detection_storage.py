"""Store detector p-values, detection cursors, and active-fingerprint uniqueness."""

import sqlalchemy as sa
from alembic import op

revision = "0016_detection_storage"
down_revision = "0015_kline_quality_reports"
branch_labels = None
depends_on = None

_ACTIVE_FINGERPRINT_WHERE = sa.text(
    "status NOT IN ('resolved', 'suppressed') AND fingerprint IS NOT NULL"
)


def upgrade() -> None:
    op.add_column(
        "anomaly_scores",
        sa.Column("p_value", sa.Float(), nullable=True),
    )
    op.create_table(
        "detection_cursors",
        sa.Column("symbol", sa.String(30), primary_key=True),
        sa.Column("interval", sa.String(10), primary_key=True),
        sa.Column("last_processed_open_time", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        if_not_exists=True,
    )
    op.create_index(
        "uq_incidents_active_fingerprint",
        "incidents",
        ["fingerprint"],
        unique=True,
        postgresql_where=_ACTIVE_FINGERPRINT_WHERE,
        sqlite_where=_ACTIVE_FINGERPRINT_WHERE,
        if_not_exists=True,
    )


def downgrade() -> None:
    op.drop_index("uq_incidents_active_fingerprint", table_name="incidents")
    op.drop_table("detection_cursors")
    op.drop_column("anomaly_scores", "p_value")
