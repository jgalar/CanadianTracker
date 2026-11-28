"""add index to skus

Revision ID: e5b1c7d83a20
Revises: c3a9d5e17f42
Create Date: 2026-11-27 00:00:00.000000

"""

from alembic import op

# revision identifiers, used by Alembic.
revision = "e5b1c7d83a20"
down_revision = "c3a9d5e17f42"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Without it, finding the products having no SKU scans the whole table for
    # each product.
    op.create_index("ix_skus_product_index", "skus", ["product_index"])


def downgrade() -> None:
    op.drop_index("ix_skus_product_index", "skus")
