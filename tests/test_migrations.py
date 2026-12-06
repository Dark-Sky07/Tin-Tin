import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from sqlalchemy import create_engine, inspect, text

from app.config import settings
from app.database import SessionLocal
from app.migrations import run_migrations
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
            with engine.connect() as conn:
                ver = conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
                self.assertEqual(ver, "0002_security")
        finally:
            engine.dispose()

    def test_v1_database_is_stamped_upgraded_and_secrets_encrypted(self):
        # Build an exact v1.0.0 schema by checking out the baseline structure via raw DDL
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "v1.db"
            engine = create_engine(f"sqlite:///{db_path}")
            with engine.begin() as conn:
                conn.execute(text(
                    "CREATE TABLE users (id INTEGER PRIMARY KEY, telegram_id INTEGER UNIQUE, is_admin BOOLEAN)"
                ))
                conn.execute(text(
                    "CREATE TABLE panels (id INTEGER PRIMARY KEY, name VARCHAR(128), base_url VARCHAR(512), "
                    "password VARCHAR(256), api_token TEXT)"
                ))
                conn.execute(text(
                    "CREATE TABLE licenses (id INTEGER PRIMARY KEY, key VARCHAR(128) UNIQUE, is_active BOOLEAN)"
                ))
                conn.execute(text(
                    "CREATE TABLE settings (key VARCHAR(128) PRIMARY KEY, value TEXT)"
                ))
                conn.execute(text("INSERT INTO panels (name, base_url, password, api_token) VALUES ('p','https://x','plainpw','plaintok')"))
                conn.execute(text("INSERT INTO licenses (key, is_active) VALUES ('TNT-FAKE-KEY-000000-AAAA', 1)"))
                conn.execute(text("INSERT INTO settings (key, value) VALUES ('zarinpal_merchant', 'plain-merchant')"))

            with patch.object(settings, "SECRET_ENCRYPTION_KEY", "migration-test-key"):
                reset_cipher_for_tests()
                run_migrations(engine)
                with engine.connect() as conn:
                    ver = conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
                    self.assertEqual(ver, "0002_security")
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
