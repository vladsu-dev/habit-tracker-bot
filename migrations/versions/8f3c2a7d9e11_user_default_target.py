"""Добавляет пользовательскую цель по умолчанию для новых привычек

Revision ID: 8f3c2a7d9e11
Revises: d2bd10f062ed
Create Date: 2026-12-18 02:53:00.000000
"""

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = "8f3c2a7d9e11"
down_revision = "d2bd10f062ed"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Добавить цель по умолчанию для существующих и новых пользователей."""
    op.add_column(
        "users",
        sa.Column("default_target", sa.Integer(), server_default="21", nullable=False),
    )
    op.create_check_constraint(
        "ck_users_default_target_positive", "users", "default_target >= 1"
    )


def downgrade() -> None:
    """Удалить пользовательскую настройку цели по умолчанию."""
    op.drop_constraint("ck_users_default_target_positive", "users", type_="check")
    op.drop_column("users", "default_target")
