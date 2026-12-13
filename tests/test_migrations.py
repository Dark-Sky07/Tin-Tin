import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from alembic import command
from sqlalchemy import create_engine, inspect, text

from app.config import settings
from app.migrations import _alembic_config, run_migrations
from app.utils.security import get_cipher, reset_cipher_for_tests


class MigrationTests(unittest.TestCase):
    def tearDown(self):
        reset_cipher_for_tests()

    def test_fresh_db_migrates_to_head(self):
        engine = create_engine("sqlite:///:memory:")
        try:
            run_migrations(engine)
            insp = inspect(engine)
            self.assertIn("alembic_version", insp.get_table_names())
            lic_cols = {c["name"] for c in insp.get_columns("licenses")}
            self.assertTrue({"key_hash", "payload", "verified_at", "cache_until"}.issubset(lic_cols))
            pay_cols = {c["name"] for c in insp.get_columns("payments")}
            self.assertTrue({"provider_ref", "receipt_file_id", "receipt_unique_id", "receipt_hash", "reviewed_by", "reject_reason"}.issubset(pay_cols))
            self.assertIn("orders", insp.get_table_names())
            self.assertIn("ticket_messages", insp.get_table_names())
            cfg_cols = {c["name"] for c in insp.get_columns("user_configs")}
            self.assertTrue({"used_gb", "last_synced", "auto_renew"}.issubset(cfg_cols))
            with engine.connect() as conn:
                ver = conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
                self.assertEqual(ver, "0005_pay_status")
        finally:
            engine.dispose()

    def test_v1_database_is_stamped_upgraded_and_secrets_encrypted(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "v1.db"
            url = f"sqlite:///{db_path}"
            engine = create_engine(url)
            # Create exact v1.0.0 schema via baseline migration, then remove alembic_version
            # to simulate a database created by v1.0.0's Base.metadata.create_all().
            cfg = _alembic_config(url)
            command.upgrade(cfg, "0001_baseline")
            with engine.begin() as conn:
                conn.execute(text("DROP TABLE alembic_version"))
                conn.execute(text("INSERT INTO panels (name, base_url, password, api_token) VALUES ('p','https://x','plainpw','plaintok')"))
                conn.execute(text("INSERT INTO licenses (key, is_active) VALUES ('TNT-FAKE-KEY-000000-AAAA', 1)"))
                conn.execute(text("INSERT INTO settings (key, value) VALUES ('zarinpal_merchant', 'plain-merchant')"))
                conn.execute(text("INSERT INTO users (telegram_id, balance) VALUES (42, 0)"))

            with patch.object(settings, "SECRET_ENCRYPTION_KEY", "migration-test-key"):
                reset_cipher_for_tests()
                run_migrations(engine)
                with engine.connect() as conn:
                    ver = conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
                    self.assertEqual(ver, "0005_pay_status")
                    pwd, tok = conn.execute(text("SELECT password, api_token FROM panels")).one()
                    self.assertTrue(pwd.startswith("ENC::"))
                    self.assertTrue(tok.startswith("ENC::"))
                    cipher = get_cipher()
                    self.assertEqual(cipher.decrypt(pwd), "plainpw")
                    self.assertEqual(cipher.decrypt(tok), "plaintok")
                    merch = conn.execute(text("SELECT value FROM settings WHERE key='zarinpal_merchant'")).scalar_one()
                    self.assertEqual(cipher.decrypt(merch), "plain-merchant")
                    active = conn.execute(text("SELECT is_active FROM licenses")).scalar_one()
                    self.assertEqual(active, 0, "forged legacy license must be revoked on upgrade")
            engine.dispose()


if __name__ == "__main__":
    unittest.main()
