import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from cryptography.fernet import Fernet

from app.config import settings
from app.database import DiscountCode, Payment, Plan, SessionLocal, get_or_create_user
from app.services.backup import MAGIC, create_encrypted_backup, decrypt_backup, restore_encrypted_backup
from app.services.sales import confirm_payment, create_pending_payment, quote_price
from app.utils.texts import delivery_text, plan_card
from tests.helpers import license_env, temp_db


class PricingTests(unittest.TestCase):
    def setUp(self):
        self._db = temp_db()
        self._db.__enter__()
        self._lic = license_env(vip=True)
        self._lic.__enter__()
        get_or_create_user(3001, "p1", "P1")
        db = SessionLocal()
        try:
            db.add(Plan(name="A&B <Pro>", price=200_000, discount_percent=10, days=30, traffic_gb=10, is_active=True))
            db.add(DiscountCode(code="VIP20", percent=20, max_uses=5, used_count=0, is_active=True))
            db.add(DiscountCode(code="OLD10", percent=10, expire_at=datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=1)))
            db.add(DiscountCode(code="FULL50", percent=50, max_uses=1, used_count=1))
            db.commit()
            self.plan_id = db.query(Plan).first().id
        finally:
            db.close()

    def tearDown(self):
        self._lic.__exit__(None, None, None)
        self._db.__exit__(None, None, None)

    def test_plan_and_code_discounts_stack(self):
        q = quote_price(self.plan_id, 3001, "vip20")
        self.assertEqual(q.error, "")
        self.assertEqual(q.base_price, 200_000)
        self.assertEqual(q.final_price, 144_000)  # 200k -> 10% = 180k -> 20% = 144k

    def test_invalid_expired_and_exhausted_codes(self):
        self.assertTrue(quote_price(self.plan_id, 3001, "OLD10").error)
        self.assertTrue(quote_price(self.plan_id, 3001, "FULL50").error)
        self.assertTrue(quote_price(self.plan_id, 3001, "NOPE").error)

    def test_code_single_use_per_user_enforced(self):
        q = quote_price(self.plan_id, 3001, "VIP20")
        pid = create_pending_payment(3001, "zarinpal", q.final_price, {"plan_id": self.plan_id, "discount_code_id": q.code_id})
        self.assertTrue(confirm_payment(pid, ref_number="r-1").changed)
        q2 = quote_price(self.plan_id, 3001, "VIP20")
        self.assertTrue(q2.error)
        # Code usage count incremented exactly once
        db = SessionLocal()
        try:
            dc = db.query(DiscountCode).filter(DiscountCode.code == "VIP20").one()
            self.assertEqual(dc.used_count, 1)
        finally:
            db.close()

    def test_discount_disabled_in_free_edition(self):
        self._lic.__exit__(None, None, None)
        self._lic = license_env(vip=False)
        self._lic.__enter__()
        q = quote_price(self.plan_id, 3001, "VIP20")
        self.assertIn("VIP", q.error)

    def test_html_escaping_in_texts(self):
        card = plan_card(SimpleNamespace(name="A&B <Pro>", traffic_gb=10, days=30, price=1000, discount_percent=0))
        self.assertIn("A&amp;B &lt;Pro&gt;", card)
        txt = delivery_text(SimpleNamespace(
            plan_name="X<Y>", panel_username="u_1", traffic_gb=10, expire_at=None,
            subscription_url="https://x.test/sub/1?a=1&b=2",
            config_links=["vless://x@h:443?a=1&b=2#tag"],
        ))
        self.assertIn("https://x.test/sub/1?a=1&amp;b=2", txt)
        self.assertIn("X&lt;Y&gt;", txt)


class BackupTests(unittest.TestCase):
    def test_encrypted_backup_roundtrip_and_tamper_detection(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "src.db"
            conn = sqlite3.connect(db_path)
            conn.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, v TEXT)")
            conn.execute("INSERT INTO t (v) VALUES ('hello')")
            conn.commit()
            conn.close()

            # Passphrase is explicit so the test is hermetic: it must not depend on
            # BACKUP_PASSWORD / SECRET_ENCRYPTION_KEY from the surrounding environment.
            buf, filename = create_encrypted_backup(db_path, passphrase="unit-test-pass")
            blob = buf.getvalue()
            self.assertTrue(blob.startswith(MAGIC))
            self.assertNotIn(b"SQLite format 3", blob, "backup must be encrypted, not plain SQLite")
            self.assertTrue(filename.endswith(".tntbak"))

            target = Path(tmp) / "restored.db"
            restore_encrypted_backup(blob, target, passphrase="unit-test-pass")
            c2 = sqlite3.connect(target)
            self.assertEqual(c2.execute("SELECT v FROM t").fetchone()[0], "hello")
            self.assertEqual(c2.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            c2.close()

            # Tampering must fail authentication
            bad = bytearray(blob)
            bad[-5] ^= 0x01
            with self.assertRaises(ValueError):
                decrypt_backup(bytes(bad), passphrase="unit-test-pass")

            # A different key can never decrypt
            with self.assertRaises(ValueError):
                decrypt_backup(blob, passphrase="wrong-key")

            # Fernet-key form works too (32-byte urlsafe b64)
            raw_key = Fernet.generate_key().decode()
            buf2, _ = create_encrypted_backup(db_path, passphrase=raw_key)
            self.assertTrue(decrypt_backup(buf2.getvalue(), passphrase=raw_key).startswith(b"SQLite format 3"))


if __name__ == "__main__":
    unittest.main()


class WalRestoreTests(unittest.TestCase):
    """A restored DB must not be corrupted by a stale WAL left over from the old file."""

    def test_restore_discards_stale_wal_sidecars(self):
        import os

        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "app.db"
            conn = sqlite3.connect(target)
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("CREATE TABLE t (x INTEGER)")
            conn.execute("INSERT INTO t VALUES (1)")
            conn.commit()
            conn.close()
            # A stale log survives next to the live database, as it does after a crash.
            wal = Path(str(target) + "-wal")
            wal.write_bytes(b"stale-pages")
            sidecar = Path(str(target) + "-shm")
            sidecar.write_bytes(b"stale-index")

            backup, _ = create_encrypted_backup(target, passphrase="k" * 20)
            restore_encrypted_backup(backup.getvalue(), target, passphrase="k" * 20)

            self.assertFalse(os.path.exists(wal), "stale -wal must be removed on restore")
            self.assertFalse(os.path.exists(sidecar), "stale -shm must be removed on restore")
            check = sqlite3.connect(target)
            try:
                self.assertEqual(check.execute("PRAGMA integrity_check").fetchone()[0], "ok")
                self.assertEqual(check.execute("SELECT COUNT(*) FROM t").fetchone()[0], 1)
            finally:
                check.close()


class AtomicBackupTests(unittest.TestCase):
    """A failed write must never leave a valid-looking but corrupt backup file."""

    def setUp(self):
        # A real file: the backup service snapshots a SQLite path, not a session.
        self._tmp = tempfile.TemporaryDirectory()
        self._db_path = Path(self._tmp.name) / "live.db"
        conn = sqlite3.connect(self._db_path)
        conn.execute("CREATE TABLE t (x INTEGER)")
        conn.execute("INSERT INTO t VALUES (1)")
        conn.commit()
        conn.close()

    def tearDown(self):
        self._tmp.cleanup()

    def test_interrupted_write_leaves_no_tntbak_behind(self):
        from unittest.mock import patch

        import app.services.backup as backup_mod

        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp)
            # Simulate the disk filling up half way through the snapshot write.
            with patch.object(backup_mod.os, "replace", side_effect=OSError("No space left on device")):
                with self.assertRaises(OSError):
                    backup_mod.write_encrypted_backup(dest, self._db_path, passphrase="k" * 20)
            leftovers = list(dest.glob("*.tntbak")) + list(dest.glob(".partial-*"))
            self.assertEqual(leftovers, [], f"partial files must be cleaned up, found {leftovers}")

    def test_successful_write_is_readable_and_private(self):
        import os
        import stat

        from app.services.backup import decrypt_backup, write_encrypted_backup

        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp)
            path = write_encrypted_backup(dest, self._db_path, passphrase="k" * 20)
            self.assertTrue(path.name.startswith("tintin_backup_"))
            self.assertEqual(stat.S_IMODE(os.stat(path).st_mode) & 0o077, 0, "backup must be 0600")
            raw = decrypt_backup(path.read_bytes(), passphrase="k" * 20)
            self.assertTrue(raw.startswith(b"SQLite format 3\x00"))

    def test_rotation_never_deletes_the_last_backup(self):
        from app.services.backup import rotate_backups, write_encrypted_backup

        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp)
            write_encrypted_backup(dest, self._db_path, passphrase="k" * 20)
            self.assertEqual(rotate_backups(dest, keep=0), 0)
            self.assertEqual(len(list(dest.glob("tintin_backup_*.tntbak"))), 1)
