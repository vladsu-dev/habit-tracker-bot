"""Хранит идентификатор отправителя до завершения попытки"""

import sqlalchemy as sa
from alembic import op

revision = "d2bd10f062ed"
down_revision = "6184a74cb103"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "reminder_deliveries", sa.Column("claim_id", sa.Uuid(), nullable=True)
    )


def downgrade() -> None:
    op.drop_column("reminder_deliveries", "claim_id")
