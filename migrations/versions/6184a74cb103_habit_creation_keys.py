"""Запоминает ключ формы для повторных запросов создания привычки"""

import sqlalchemy as sa
from alembic import op

revision = "6184a74cb103"
down_revision = "fdb1d9b6050b"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("habits", sa.Column("creation_key", sa.Uuid(), nullable=True))
    op.create_index(
        "uq_habits_user_creation_key",
        "habits",
        ["user_id", "creation_key"],
        unique=True,
    )


def downgrade() -> None:
    op.drop_index("uq_habits_user_creation_key", table_name="habits")
    op.drop_column("habits", "creation_key")
