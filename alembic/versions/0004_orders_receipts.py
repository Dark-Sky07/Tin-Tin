"""Order state machine table + manual payment receipt/audit columns.

Revision ID: 0004_orders
Revises: 0003_provider_ref
Create Date: 2026-12-06
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0004_orders"
down_revision: Union[str, None] = "0003_provider_ref"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "orders",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("payment_id", sa.Integer(), sa.ForeignKey("payments.id"), nullable=False, unique=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.telegram_id"), nullable=False),
        sa.Column("plan_id", sa.Integer(), sa.ForeignKey("plans.id"), nullable=True),
        sa.Column("renew_config_id", sa.Integer(), sa.ForeignKey("user_configs.id"), nullable=True),
        sa.Column("panel_id", sa.Integer(), sa.ForeignKey("panels.id"), nullable=True),
        sa.Column("panel_username", sa.String(128), nullable=True),
        sa.Column("idempotency_key", sa.String(128), nullable=False, unique=True),
        sa.Column("status", sa.String(32), nullable=False, server_default="pending_payment"),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("panel_snapshot", sa.JSON(), nullable=True),
        sa.Column("config_id", sa.Integer(), sa.ForeignKey("user_configs.id"), nullable=True),
        sa.Column("delivered", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("created_at", sa.DateTime(), nullable=True),
        sa.Column("updated_at", sa.DateTime(), nullable=True),
    )
    op.create_index("ix_orders_payment_id", "orders", ["payment_id"], unique=True)
    op.create_index("ix_orders_user_id", "orders", ["user_id"])
    op.create_index("ix_orders_status", "orders", ["status"])

    with op.batch_alter_table("payments") as batch:
        batch.add_column(sa.Column("receipt_file_id", sa.String(256), nullable=True))
        batch.add_column(sa.Column("receipt_unique_id", sa.String(128), nullable=True))
        batch.add_column(sa.Column("receipt_type", sa.String(32), nullable=True))
        batch.add_column(sa.Column("receipt_note", sa.Text(), nullable=True))
        batch.add_column(sa.Column("receipt_hash", sa.String(128), nullable=True))
        batch.add_column(sa.Column("submitted_at", sa.DateTime(), nullable=True))
        batch.add_column(sa.Column("reviewed_by", sa.Integer(), nullable=True))
        batch.add_column(sa.Column("reviewed_at", sa.DateTime(), nullable=True))
        batch.add_column(sa.Column("reject_reason", sa.Text(), nullable=True))
        batch.add_column(sa.Column("updated_at", sa.DateTime(), nullable=True))
    op.create_index("ix_payments_receipt_unique_id", "payments", ["receipt_unique_id"])
    op.create_index("ix_payments_receipt_hash", "payments", ["receipt_hash"])

    with op.batch_alter_table("user_configs") as batch:
        batch.add_column(sa.Column("used_gb", sa.Float(), nullable=True, server_default="0"))
        batch.add_column(sa.Column("last_synced", sa.DateTime(), nullable=True))
        batch.add_column(sa.Column("auto_renew", sa.Boolean(), nullable=True, server_default=sa.false()))

    op.create_table(
        "ticket_messages",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("ticket_id", sa.Integer(), sa.ForeignKey("tickets.id"), nullable=False),
        sa.Column("sender_id", sa.Integer(), nullable=False),
        sa.Column("is_admin", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("file_id", sa.String(256), nullable=True),
        sa.Column("file_type", sa.String(32), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=True),
    )
    op.create_index("ix_ticket_messages_ticket_id", "ticket_messages", ["ticket_id"])


def downgrade() -> None:
    op.drop_table("ticket_messages")
    with op.batch_alter_table("user_configs") as batch:
        batch.drop_column("auto_renew")
        batch.drop_column("last_synced")
        batch.drop_column("used_gb")
    op.drop_index("ix_payments_receipt_hash", table_name="payments")
    op.drop_index("ix_payments_receipt_unique_id", table_name="payments")
    with op.batch_alter_table("payments") as batch:
        for col in (
            "updated_at", "reject_reason", "reviewed_at", "reviewed_by", "submitted_at",
            "receipt_hash", "receipt_note", "receipt_type", "receipt_unique_id", "receipt_file_id",
        ):
            batch.drop_column(col)
    op.drop_table("orders")
