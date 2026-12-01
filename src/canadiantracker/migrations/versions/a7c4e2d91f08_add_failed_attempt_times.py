"""add the times of the failed attempts

Revision ID: a7c4e2d91f08
Revises: f5a3c0d91b7e
Create Date: 2026-12-01 00:00:00.000000

"""

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = "a7c4e2d91f08"
down_revision = "f5a3c0d91b7e"
branch_labels = None
depends_on = None

_COLUMNS = (
    ("categories", "listing_failed"),
    ("products_static", "skus_check_failed"),
    ("skus", "price_check_failed"),
)


def upgrade() -> None:
    # Unknown for the existing entries.
    for table, column in _COLUMNS:
        op.add_column(table, sa.Column(column, sa.DateTime(), nullable=True))


def downgrade() -> None:
    for table, column in _COLUMNS:
        op.drop_column(table, column)
