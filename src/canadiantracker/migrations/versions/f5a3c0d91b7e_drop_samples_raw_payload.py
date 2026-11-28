"""drop samples.raw_payload

Revision ID: f5a3c0d91b7e
Revises: e92b6f4c1a57
Create Date: 2026-11-28 00:00:00.000000

"""

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = "f5a3c0d91b7e"
down_revision = "e92b6f4c1a57"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # The responses of the retailer took most of the space of the database, and
    # weren't used.
    op.drop_column("samples", "raw_payload")


def downgrade() -> None:
    # The contents can't be restored.
    op.add_column("samples", sa.Column("raw_payload", sa.String(), nullable=True))
