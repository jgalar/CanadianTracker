"""add skus.price_checked

Revision ID: d4a7e19b6c35
Revises: c81f3a5e92d4
Create Date: 2026-11-27 00:00:00.000000

"""

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = "d4a7e19b6c35"
down_revision = "c81f3a5e92d4"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Unknown for the existing SKUs: only their samples tell how recent they are.
    op.add_column("skus", sa.Column("price_checked", sa.DateTime(), nullable=True))


def downgrade() -> None:
    op.drop_column("skus", "price_checked")
