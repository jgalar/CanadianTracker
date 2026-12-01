"""add where to resume the listing of a category

Revision ID: b8d1f5a3e627
Revises: a7c4e2d91f08
Create Date: 2026-12-01 00:00:00.000000

"""

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = "b8d1f5a3e627"
down_revision = "a7c4e2d91f08"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # No listing to resume in the existing databases.
    op.add_column("categories", sa.Column("resume_page", sa.Integer()))
    op.add_column("categories", sa.Column("resume_incomplete", sa.Boolean()))
    op.add_column("categories", sa.Column("resume_time", sa.DateTime()))


def downgrade() -> None:
    for column in ("resume_page", "resume_incomplete", "resume_time"):
        op.drop_column("categories", column)
