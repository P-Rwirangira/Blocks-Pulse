"""Store per-feature drift reports between reference and current windows."""

import sqlalchemy as sa
from alembic import op

revision = "0018_drift_reports"
down_revision = "0017_dataset_manifests"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "drift_reports",
        sa.Column("drift_report_id", sa.String(64), primary_key=True),
        sa.Column("entity_id", sa.String(160), nullable=False),
        sa.Column("feature_name", sa.String(100), nullable=False),
        sa.Column("reference_start", sa.DateTime(timezone=True), nullable=False),
        sa.Column("reference_end", sa.DateTime(timezone=True), nullable=False),
        sa.Column("current_start", sa.DateTime(timezone=True), nullable=False),
        sa.Column("current_end", sa.DateTime(timezone=True), nullable=False),
        sa.Column("psi", sa.Float(), nullable=False),
        sa.Column("level", sa.String(30), nullable=False),
        sa.Column("computed_at", sa.DateTime(timezone=True), nullable=False),
        if_not_exists=True,
    )
    for name in ("entity_id", "feature_name", "computed_at"):
        op.create_index(
            f"ix_drift_reports_{name}",
            "drift_reports",
            [name],
            if_not_exists=True,
        )


def downgrade() -> None:
    for name in ("computed_at", "feature_name", "entity_id"):
        op.drop_index(f"ix_drift_reports_{name}", table_name="drift_reports")
    op.drop_table("drift_reports")
