"""lembretes de candidatura e data da entrevista

Revision ID: 004
Revises: 003
Create Date: 2026-12-30

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "004"
down_revision: str | None = "003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("jobs", sa.Column("interview_at", sa.DateTime(timezone=True)))
    op.add_column("jobs", sa.Column("reminded_at", sa.DateTime(timezone=True)))
    # quem já está em entrevista conta como entrevista desde a última mudança
    op.execute("UPDATE jobs SET interview_at = status_changed_at WHERE status = 'interview'")


def downgrade() -> None:
    op.drop_column("jobs", "reminded_at")
    op.drop_column("jobs", "interview_at")
