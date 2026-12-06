import tempfile
import unittest
from pathlib import Path

from cryptography.fernet import Fernet

from app.config import settings
from app.database import get_setting, set_setting
from app.utils.ratelimit import RateLimiter
from tests.helpers import license_env, temp_db


class AdminIdsTests(unittest.TestCase):
    def setUp(self):
        self._orig = (settings.ADMIN_ID, settings.ADMIN_IDS_RAW)

    def tearDown(self):
        settings.ADMIN_ID, settings.ADMIN_IDS_RAW = self._orig

    def test_admin_ids_includes_primary_and_extra(self):
        settings.ADMIN_ID = 111
        settings.ADMIN_IDS_RAW = "222, 333 444;bad,"
        self.assertEqual(settings.admin_ids, {111, 222, 333, 444})

    def test_admin_ids_empty_is_safe(self):
        settings.ADMIN_ID = 0
        settings.ADMIN_IDS_RAW = ""
        self.assertEqual(settings.admin_ids, set())


class RateLimiterTests(unittest.TestCase):
    def test_window_and_min_interval(self):
        rl = RateLimiter(limit=3, window=2.0, min_interval=0.0)
        self.assertTrue(rl.allow(1, now=0.0))
        self.assertTrue(rl.allow(1, now=0.1))
        self.assertTrue(rl.allow(1, now=0.2))
        self.assertFalse(rl.allow(1, now=0.3), "4th event inside window rejected")
        self.assertTrue(rl.allow(2, now=0.3), "other users are unaffected")
        self.assertTrue(rl.allow(1, now=2.5), "allowed after window slides")
        rl2 = RateLimiter(limit=10, window=1.0, min_interval=1.0)
        self.assertTrue(rl2.allow("a", now=0.0))
        self.assertFalse(rl2.allow("a", now=0.5), "cooldown blocks rapid repeats")


class SeededSettingsTests(unittest.TestCase):
    def test_defaults_used_by_handlers_exist_after_init(self):
        with temp_db():
            from app.database import init_db, _seed_defaults
            _seed_defaults()
            for key in ("wallet_min_charge", "wallet_max_charge", "referral_first_only",
                        "compensation_mode", "auto_backup_enabled", "terms_of_service", "privacy_policy"):
                self.assertNotEqual(get_setting(key, "__missing__"), "__missing__", f"{key} must be seeded")

    def test_policy_text_roundtrip_and_empty_reset(self):
        with temp_db():
            from app.database import _seed_defaults
            _seed_defaults()
            set_setting("terms_of_service", "خط اول <قوانین>\nخط دوم")
            self.assertIn("<قوانین>", get_setting("terms_of_service"))
            set_setting("terms_of_service", "")
            self.assertEqual(get_setting("terms_of_service"), "")


class BackupKeySourceTests(unittest.TestCase):
    def test_backup_key_from_env_password_and_fernet_key(self):
        import sqlite3
        from unittest.mock import patch
        from app.services.backup import create_encrypted_backup, decrypt_backup

        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "x.db"
            c = sqlite3.connect(db)
            c.execute("CREATE TABLE t (a int)")
            c.execute("INSERT INTO t VALUES (7)")
            c.commit()
            c.close()

            # Explicit passphrase beats any BACKUP_PASSWORD exported by the runner.
            buf, _ = create_encrypted_backup(db, passphrase="passphrase-from-env")
            blob = buf.getvalue()
            self.assertTrue(decrypt_backup(blob, passphrase="passphrase-from-env").startswith(b"SQLite format 3"))
            with self.assertRaises(ValueError):
                decrypt_backup(blob, passphrase="different")

            # Environment fallback still works when no explicit passphrase is given.
            with patch.dict("os.environ", {"BACKUP_PASSWORD": "env-only-pass"}, clear=False):
                buf_env, _ = create_encrypted_backup(db)
                self.assertTrue(decrypt_backup(buf_env.getvalue()).startswith(b"SQLite format 3"))

            raw_key = Fernet.generate_key().decode()
            buf2, _ = create_encrypted_backup(db, passphrase=raw_key)
            self.assertTrue(decrypt_backup(buf2.getvalue(), passphrase=raw_key).startswith(b"SQLite format 3"))


if __name__ == "__main__":
    unittest.main()
