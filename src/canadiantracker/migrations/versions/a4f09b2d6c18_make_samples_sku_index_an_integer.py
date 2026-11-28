"""make samples.sku_index an integer

Revision ID: a4f09b2d6c18
Revises: e5b1c7d83a20
Create Date: 2026-11-27 00:00:00.000000

"""

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = "a4f09b2d6c18"
down_revision = "e5b1c7d83a20"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # The column was created as text, unlike skus.index, which it refers to.
    # SQLite then can't use its index to compare the two.
    db = op.get_bind()

    # Converting something else than an integer would silently lose it.
    num_invalid = db.execute(
        sa.text(
            "SELECT count(*) FROM samples "
            "WHERE CAST(CAST(sku_index AS INTEGER) AS TEXT) != sku_index"
        )
    ).scalar_one()
    if num_invalid != 0:
        raise RuntimeError(f"{num_invalid} samples have a non-integer sku_index")

    # SQLite can't change the type of a column: the table is rebuilt.
    with op.batch_alter_table("samples") as batch_op:
        batch_op.alter_column(
            "sku_index", existing_type=sa.String(), type_=sa.Integer(), nullable=False
        )


def downgrade() -> None:
    with op.batch_alter_table("samples") as batch_op:
        batch_op.alter_column(
            "sku_index", existing_type=sa.Integer(), type_=sa.String(), nullable=False
        )
