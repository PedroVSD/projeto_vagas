"""acompanhamento de candidaturas e fila de avaliação

Revision ID: 003
Revises: 002
Create Date: 2026-12-20

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "003"
down_revision: str | None = "002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "jobs", sa.Column("status", sa.String(length=20), server_default="new", nullable=False)
    )
    op.add_column("jobs", sa.Column("status_changed_at", sa.DateTime(timezone=True)))
    op.add_column("jobs", sa.Column("applied_at", sa.DateTime(timezone=True)))
    op.add_column("jobs", sa.Column("notes", sa.Text()))
    op.create_index("ix_jobs_status", "jobs", ["status"])

    op.add_column("job_scores", sa.Column("evaluated_at", sa.DateTime(timezone=True)))
    op.add_column(
        "job_scores", sa.Column("rules_version", sa.Integer(), server_default="0", nullable=False)
    )
    # vagas que o LLM já analisou não voltam para a fila
    op.execute("UPDATE job_scores SET evaluated_at = updated_at WHERE llm_score IS NOT NULL")


def downgrade() -> None:
    op.drop_column("job_scores", "rules_version")
    op.drop_column("job_scores", "evaluated_at")
    op.drop_index("ix_jobs_status", table_name="jobs")
    op.drop_column("jobs", "notes")
    op.drop_column("jobs", "applied_at")
    op.drop_column("jobs", "status_changed_at")
    op.drop_column("jobs", "status")
