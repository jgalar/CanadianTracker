"""add categories and product_categories tables

Revision ID: c3a9d5e17f42
Revises: b7e2f4a91c35
Create Date: 2026-11-27 18:00:00.000000

"""

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = "c3a9d5e17f42"
down_revision = "b7e2f4a91c35"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "categories",
        sa.Column("index", sa.Integer(), nullable=False),
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("parent_index", sa.Integer(), nullable=True),
        sa.Column("url", sa.String(), nullable=True),
        sa.Column("first_seen", sa.DateTime(), nullable=False),
        sa.Column("last_seen", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["parent_index"],
            ["categories.index"],
            name=op.f("fk_categories_parent_index_categories"),
        ),
        sa.PrimaryKeyConstraint("index", name=op.f("pk_categories")),
        sa.UniqueConstraint("id", name=op.f("uq_categories_id")),
    )
    op.create_table(
        "product_categories",
        sa.Column("product_index", sa.Integer(), nullable=False),
        sa.Column("category_index", sa.Integer(), nullable=False),
        sa.Column("first_seen", sa.DateTime(), nullable=False),
        sa.Column("last_seen", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["product_index"],
            ["products_static.index"],
            name=op.f("fk_product_categories_product_index_products_static"),
        ),
        sa.ForeignKeyConstraint(
            ["category_index"],
            ["categories.index"],
            name=op.f("fk_product_categories_category_index_categories"),
        ),
        sa.PrimaryKeyConstraint(
            "product_index", "category_index", name=op.f("pk_product_categories")
        ),
    )
    op.create_index(
        op.f("ix_product_categories_category_index"),
        "product_categories",
        ["category_index"],
    )


def downgrade() -> None:
    op.drop_index(
        op.f("ix_product_categories_category_index"), table_name="product_categories"
    )
    op.drop_table("product_categories")
    op.drop_table("categories")
