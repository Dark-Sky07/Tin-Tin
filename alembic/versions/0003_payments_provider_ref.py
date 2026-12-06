"""Add provider_ref column for cross-payment double-spend protection.

Revision ID: 0003_provider_ref
Revises: 0002_security
Create Date: 2026-12-06
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0003_provider_ref"
down_revision: Union[str, None] = "0002_security"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("payments") as batch:
        batch.add_column(sa.Column("provider_ref", sa.String(160), nullable=True))
    op.create_index("ix_payments_provider_ref", "payments", ["provider_ref"])
    op.create_index(
        "uq_payments_gateway_provider_ref",
        "payments",
        ["gateway", "provider_ref"],
        unique=True,
        postgresql_where=sa.text("provider_ref IS NOT NULL"),
        sqlite_where=sa.text("provider_ref IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_index("uq_payments_gateway_provider_ref", table_name="payments")
    op.drop_index("ix_payments_provider_ref", table_name="payments")
    with op.batch_alter_table("payments") as batch:
        batch.drop_column("provider_ref")
