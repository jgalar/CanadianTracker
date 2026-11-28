"""add products_static.skus_checked

Revision ID: c81f3a5e92d4
Revises: a4f09b2d6c18
Create Date: 2026-11-27 00:00:00.000000

"""

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = "c81f3a5e92d4"
down_revision = "a4f09b2d6c18"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Unknown for the existing products: their SKUs are due to be fetched.
    op.add_column(
        "products_static", sa.Column("skus_checked", sa.DateTime(), nullable=True)
    )


def downgrade() -> None:
    op.drop_column("products_static", "skus_checked")
