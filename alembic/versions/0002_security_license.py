"""Fail-closed licensing columns + encrypt existing plaintext secrets at rest.

Revision ID: 0002_security
Revises: 0001_baseline
Create Date: 2026-12-06
"""
import hashlib
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

from app.database import SECRET_SETTING_KEYS
from app.utils.security import get_cipher, register_secret

revision: str = "0002_security"
down_revision: Union[str, None] = "0001_baseline"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("licenses") as batch:
        batch.alter_column("key", existing_type=sa.String(128), type_=sa.String(512), existing_nullable=False)
        batch.add_column(sa.Column("key_hash", sa.String(64), nullable=True))
        batch.add_column(sa.Column("license_id", sa.String(128), nullable=True))
        batch.add_column(sa.Column("verified_at", sa.DateTime(), nullable=True))
        batch.add_column(sa.Column("cache_until", sa.DateTime(), nullable=True))
        batch.add_column(sa.Column("payload", sa.JSON(), nullable=True))
    op.create_index("ix_licenses_key_hash", "licenses", ["key_hash"], unique=True)

    with op.batch_alter_table("panels") as batch:
        batch.alter_column("password", existing_type=sa.String(256), type_=sa.String(512), existing_nullable=True)
        batch.add_column(sa.Column("subscription_base_url", sa.String(512), nullable=True))

    bind = op.get_bind()
    # Revoke unverifiable legacy placeholder licenses (fail-closed on upgrade).
    rows = bind.execute(sa.text("SELECT id, key FROM licenses")).fetchall()
    for row_id, key in rows:
        digest = hashlib.sha256((key or "").encode("utf-8")).hexdigest()
        bind.execute(
            sa.text("UPDATE licenses SET key_hash = :h, is_active = 0 WHERE id = :i"),
            {"h": digest, "i": row_id},
        )

    # Encrypt any legacy plaintext panel credentials and secret settings in place.
    cipher = get_cipher()
    for row_id, pwd, tok in bind.execute(sa.text("SELECT id, password, api_token FROM panels")).fetchall():
        new_pwd = pwd
        new_tok = tok
        if pwd and not cipher.is_encrypted(pwd):
            register_secret(pwd)
            new_pwd = cipher.encrypt(pwd)
        if tok and not cipher.is_encrypted(tok):
            register_secret(tok)
            new_tok = cipher.encrypt(tok)
        if new_pwd != pwd or new_tok != tok:
            bind.execute(
                sa.text("UPDATE panels SET password = :p, api_token = :t WHERE id = :i"),
                {"p": new_pwd, "t": new_tok, "i": row_id},
            )
    if SECRET_SETTING_KEYS:
        keys = list(SECRET_SETTING_KEYS)
        q = sa.text("SELECT key, value FROM settings WHERE key IN :keys").bindparams(sa.bindparam("keys", expanding=True))
        for key, val in bind.execute(q, {"keys": keys}).fetchall():
            if val and not cipher.is_encrypted(val):
                register_secret(val)
                bind.execute(
                    sa.text("UPDATE settings SET value = :v WHERE key = :k"),
                    {"v": cipher.encrypt(val), "k": key},
                )


def downgrade() -> None:
    # Note: downgrade does NOT decrypt secrets back to plaintext on purpose.
    with op.batch_alter_table("panels") as batch:
        batch.drop_column("subscription_base_url")
    op.drop_index("ix_licenses_key_hash", table_name="licenses")
    with op.batch_alter_table("licenses") as batch:
        batch.drop_column("payload")
        batch.drop_column("cache_until")
        batch.drop_column("verified_at")
        batch.drop_column("license_id")
        batch.drop_column("key_hash")
