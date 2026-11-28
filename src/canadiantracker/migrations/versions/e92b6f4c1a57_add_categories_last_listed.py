"""add categories.last_listed

Revision ID: e92b6f4c1a57
Revises: d4a7e19b6c35
Create Date: 2026-11-27 00:00:00.000000

"""

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = "e92b6f4c1a57"
down_revision = "d4a7e19b6c35"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Unknown for the existing categories.
    op.add_column("categories", sa.Column("last_listed", sa.DateTime(), nullable=True))


def downgrade() -> None:
    op.drop_column("categories", "last_listed")
