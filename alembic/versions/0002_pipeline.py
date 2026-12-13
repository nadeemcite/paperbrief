"""pipeline: job progress and usage, chunk offsets, translated quotes

Revision ID: 0002
Revises: 0001
"""

import sqlalchemy as sa
from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("jobs") as batch:
        batch.alter_column("user_id", existing_type=sa.Integer(), nullable=True)
        batch.add_column(
            sa.Column("refunded", sa.Boolean(), server_default=sa.false(), nullable=False)
        )
        batch.add_column(sa.Column("stages_done", sa.JSON(), nullable=True))
        batch.add_column(sa.Column("usage", sa.JSON(), nullable=True))
        batch.add_column(sa.Column("attempts", sa.Integer(), server_default="0", nullable=False))
        batch.add_column(sa.Column("heartbeat_at", sa.DateTime(timezone=True), nullable=True))
    with op.batch_alter_table("paper_chunks") as batch:
        batch.add_column(sa.Column("char_start", sa.Integer(), nullable=True))
        batch.add_column(sa.Column("char_end", sa.Integer(), nullable=True))
    with op.batch_alter_table("paper_sections") as batch:
        batch.add_column(sa.Column("heading_original", sa.String(300), nullable=True))
        batch.add_column(sa.Column("char_start", sa.Integer(), nullable=True))
    with op.batch_alter_table("quote_spans") as batch:
        batch.add_column(
            sa.Column("is_translated", sa.Boolean(), server_default=sa.false(), nullable=False)
        )


def downgrade() -> None:
    with op.batch_alter_table("quote_spans") as batch:
        batch.drop_column("is_translated")
    with op.batch_alter_table("paper_sections") as batch:
        batch.drop_column("char_start")
        batch.drop_column("heading_original")
    with op.batch_alter_table("paper_chunks") as batch:
        batch.drop_column("char_end")
        batch.drop_column("char_start")
    with op.batch_alter_table("jobs") as batch:
        batch.drop_column("heartbeat_at")
        batch.drop_column("attempts")
        batch.drop_column("usage")
        batch.drop_column("stages_done")
        batch.drop_column("refunded")
        batch.alter_column("user_id", existing_type=sa.Integer(), nullable=False)
