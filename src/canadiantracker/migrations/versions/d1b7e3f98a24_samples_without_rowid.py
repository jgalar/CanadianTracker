"""store the samples of a SKU together, without rowid

Revision ID: d1b7e3f98a24
Revises: c9e2a4b7d156
Create Date: 2026-12-02 00:00:00.000000

"""

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = "d1b7e3f98a24"
down_revision = "c9e2a4b7d156"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # The table is keyed on the SKU and the time, instead of an index, and has no
    # other index.  It is rebuilt: SQLite can't change that in place.
    #
    # Of samples of a SKU having the same time, the first is kept.
    db = op.get_bind()
    db.execute(
        sa.text(
            """
            CREATE TABLE samples_new (
                sku_index INTEGER NOT NULL,
                sample_time INTEGER NOT NULL,
                in_promo BOOLEAN NOT NULL,
                price_cents INTEGER NOT NULL,
                CONSTRAINT pk_samples PRIMARY KEY (sku_index, sample_time),
                CONSTRAINT fk_samples_sku_index_skus
                    FOREIGN KEY(sku_index) REFERENCES skus ("index")
            ) WITHOUT ROWID
            """
        )
    )
    db.execute(
        sa.text(
            """
            INSERT OR IGNORE INTO samples_new
                (sku_index, sample_time, in_promo, price_cents)
            SELECT sku_index, sample_time, in_promo, price_cents
            FROM samples ORDER BY sku_index, sample_time, "index"
            """
        )
    )
    op.drop_table("samples")
    op.rename_table("samples_new", "samples")


def downgrade() -> None:
    db = op.get_bind()
    db.execute(
        sa.text(
            """
            CREATE TABLE samples_new (
                "index" INTEGER NOT NULL,
                sample_time INTEGER NOT NULL,
                sku_index INTEGER NOT NULL,
                in_promo BOOLEAN NOT NULL,
                price_cents INTEGER NOT NULL,
                CONSTRAINT pk_samples PRIMARY KEY ("index"),
                CONSTRAINT fk_samples_sku_index_skus
                    FOREIGN KEY(sku_index) REFERENCES skus ("index")
            )
            """
        )
    )
    db.execute(
        sa.text(
            """
            INSERT INTO samples_new (sample_time, sku_index, in_promo, price_cents)
            SELECT sample_time, sku_index, in_promo, price_cents
            FROM samples ORDER BY sample_time, sku_index
            """
        )
    )
    op.drop_table("samples")
    op.rename_table("samples_new", "samples")
    op.create_index("ix_samples_sku_index", "samples", ["sku_index"])
