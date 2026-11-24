"""Store real-data evaluation dataset manifests."""

import sqlalchemy as sa
from alembic import op

revision = "0017_dataset_manifests"
down_revision = "0016_detection_storage"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "dataset_manifests",
        sa.Column("manifest_id", sa.String(64), primary_key=True),
        sa.Column("symbol", sa.String(30), nullable=False),
        sa.Column("interval", sa.String(10), nullable=False),
        sa.Column("start_time", sa.DateTime(timezone=True), nullable=False),
        sa.Column("end_time", sa.DateTime(timezone=True), nullable=False),
        sa.Column("row_count", sa.Integer(), nullable=False),
        sa.Column("content_hash", sa.String(64), nullable=False),
        sa.Column("fetched_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("source", sa.String(40), nullable=False),
        if_not_exists=True,
    )
    for name in ("symbol", "interval", "content_hash", "fetched_at"):
        op.create_index(
            f"ix_dataset_manifests_{name}",
            "dataset_manifests",
            [name],
            if_not_exists=True,
        )


def downgrade() -> None:
    for name in ("fetched_at", "content_hash", "interval", "symbol"):
        op.drop_index(f"ix_dataset_manifests_{name}", table_name="dataset_manifests")
    op.drop_table("dataset_manifests")
