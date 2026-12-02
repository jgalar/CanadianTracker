"""store samples.sample_time as seconds since the Unix epoch

Revision ID: c9e2a4b7d156
Revises: b8d1f5a3e627
Create Date: 2026-12-02 00:00:00.000000

"""

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = "c9e2a4b7d156"
down_revision = "b8d1f5a3e627"
branch_labels = None
depends_on = None


def _rebuild(sample_time_type: sa.types.TypeEngine, sample_time_expr: str) -> None:
    # SQLite can't change the type of a column and convert its values: the table
    # is rebuilt.  The times are local, as the 'utc' and 'localtime' modifiers
    # of SQLite expect.  The fractions of seconds are lost.
    db = op.get_bind()
    column_type = sample_time_type.compile(dialect=db.dialect)

    db.execute(
        sa.text(
            f"""
            CREATE TABLE samples_new (
                "index" INTEGER NOT NULL,
                sample_time {column_type} NOT NULL,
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
    # A time SQLite can't convert gives NULL, which the NOT NULL constraint
    # refuses, aborting the migration.
    db.execute(
        sa.text(
            f"""
            INSERT INTO samples_new
                ("index", sample_time, sku_index, in_promo, price_cents)
            SELECT "index", {sample_time_expr}, sku_index, in_promo, price_cents
            FROM samples ORDER BY "index"
            """
        )
    )
    op.drop_table("samples")
    op.rename_table("samples_new", "samples")
    op.create_index("ix_samples_sku_index", "samples", ["sku_index"])


def upgrade() -> None:
    _rebuild(sa.Integer(), "CAST(strftime('%s', sample_time, 'utc') AS INTEGER)")


def downgrade() -> None:
    _rebuild(sa.DateTime(), "datetime(sample_time, 'unixepoch', 'localtime')")
