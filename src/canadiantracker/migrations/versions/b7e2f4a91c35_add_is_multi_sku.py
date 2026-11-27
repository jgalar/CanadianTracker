"""products_static: add is_multi_sku

Revision ID: b7e2f4a91c35
Revises: ac8256c291d4
Create Date: 2026-11-27 12:00:00.000000

"""

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = "b7e2f4a91c35"
down_revision = "ac8256c291d4"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # NULL means that this is not known yet.
    op.add_column("products_static", sa.Column("is_multi_sku", sa.Boolean()))


def downgrade() -> None:
    op.drop_column("products_static", "is_multi_sku")
