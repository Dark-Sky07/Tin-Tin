"""Composite index for the two hot payment queries the scheduler runs every few minutes.

Both the stale-payment reconciliation and the manual-receipt queue filter on
``payments.status`` alone (no usable index before this), so every run scanned the
whole payments table. That grows linearly with sales and was the single most
expensive periodic query in the bot.

Revision ID: 0005_pay_status
Revises: 0004_orders
Create Date: 2026-12-06
"""
from typing import Sequence, Union

from alembic import op

revision: str = "0005_pay_status"
down_revision: Union[str, None] = "0004_orders"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_index("ix_payments_status_updated", "payments", ["status", "updated_at"])
    # The reconciliation query also keys off receipt_file_id being NULL for manual
    # checkouts; status+updated_at already narrows it to a handful of rows.
    op.create_index("ix_payments_user_status", "payments", ["user_id", "status"])



def downgrade() -> None:
    op.drop_index("ix_payments_user_status", table_name="payments")
    op.drop_index("ix_payments_status_updated", table_name="payments")
