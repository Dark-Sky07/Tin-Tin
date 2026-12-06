import logging
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from sqlalchemy import text

from app.config import settings
from app.database import Panel, SessionLocal, Setting, get_setting, set_setting
from app.utils import security
from app.utils.security import SecretCipher, SecretDecryptionError, redact, reset_cipher_for_tests
from tests.helpers import temp_db


class SecurityTests(unittest.TestCase):
    def tearDown(self):
        reset_cipher_for_tests()

    def test_cipher_roundtrip_and_wrong_key_fails_closed(self):
        c1 = SecretCipher(key="passphrase-one", secrets_dir="/tmp/unused-tintin")
        enc = c1.encrypt("super-secret-password")
        self.assertTrue(enc.startswith("ENC::"))
        self.assertNotIn("super-secret", enc)
        self.assertEqual(c1.encrypt(enc), enc)  # idempotent
        self.assertEqual(c1.decrypt(enc), "super-secret-password")
        c2 = SecretCipher(key="passphrase-two", secrets_dir="/tmp/unused-tintin")
        with self.assertRaises(SecretDecryptionError):
            c2.decrypt(enc)

    def test_auto_generated_key_file_has_0600_perms(self):
        with tempfile.TemporaryDirectory() as tmp:
            c = SecretCipher(key="", secrets_dir=tmp)
            key_path = Path(tmp) / "fernet.key"
            self.assertTrue(key_path.exists())
            self.assertTrue(security.is_secure_file(key_path))
            c2 = SecretCipher(key="", secrets_dir=tmp)
            token = c.encrypt("abc")
            self.assertEqual(c2.decrypt(token), "abc")

    def test_panel_secrets_encrypted_at_rest_in_db(self):
        with tempfile.TemporaryDirectory() as tmp, temp_db():
            with patch.object(settings, "SECRET_ENCRYPTION_KEY", "test-encryption-key"):
                reset_cipher_for_tests()
                db = SessionLocal()
                try:
                    p = Panel(name="p1", panel_type="marzban", base_url="https://panel.example", password="MyP@ss123", api_token="tok-abc-xyz")
                    db.add(p)
                    db.commit()
                    pid = p.id
                    raw_pwd, raw_tok = db.execute(text("SELECT password, api_token FROM panels WHERE id=:i"), {"i": pid}).one()
                    self.assertTrue(raw_pwd.startswith("ENC::"))
                    self.assertTrue(raw_tok.startswith("ENC::"))
                    self.assertNotIn("MyP@ss123", raw_pwd)
                    db.expunge_all()
                    loaded = db.get(Panel, pid)
                    self.assertEqual(loaded.password, "MyP@ss123")
                    self.assertEqual(loaded.api_token, "tok-abc-xyz")
                finally:
                    db.close()

    def test_secret_settings_encrypted_at_rest(self):
        with tempfile.TemporaryDirectory() as tmp, temp_db():
            with patch.object(settings, "SECRET_ENCRYPTION_KEY", "test-encryption-key"):
                reset_cipher_for_tests()
                set_setting("zarinpal_merchant", "merchant-uuid-123456")
                set_setting("welcome_text", "hello-plain")
                db = SessionLocal()
                try:
                    raw = db.get(Setting, "zarinpal_merchant").value
                    self.assertTrue(raw.startswith("ENC::"))
                    self.assertEqual(db.get(Setting, "welcome_text").value, "hello-plain")
                finally:
                    db.close()
                self.assertEqual(get_setting("zarinpal_merchant"), "merchant-uuid-123456")

    def test_redaction_masks_tokens_and_query_secrets(self):
        sample = "Failed: token 123456789:AAbbCCddEEffGGhhIIjjKKllMMnnOOppQ Bearer abcdef123456789 api_key=mysecretkey"
        out = redact(sample)
        self.assertNotIn("AAbbCCdd", out)
        self.assertNotIn("abcdef123456789", out)
        self.assertNotIn("mysecretkey", out)
        security.register_secret("panel-pass-9988")
        self.assertNotIn("panel-pass-9988", redact("err panel-pass-9988"))

    def test_logging_filter_redacts_args(self):
        import io
        stream = io.StringIO()
        handler = logging.StreamHandler(stream)
        handler.addFilter(security.RedactingFilter())
        logger = logging.getLogger("test.redact")
        logger.setLevel(logging.INFO)
        logger.propagate = False
        logger.addHandler(handler)
        try:
            logger.info("connect with %s", "123456789:AAbbCCddEEffGGhhIIjjKKllMMnnOOppQ")
        finally:
            logger.removeHandler(handler)
        self.assertNotIn("AAbbCCdd", stream.getvalue())
        self.assertIn("REDACTED", stream.getvalue())

    def test_join_base_url_preserves_web_base_path(self):
        self.assertEqual(
            security.join_base_url("https://host:2053/secretpath/", "/panel/api/inbounds/list"),
            "https://host:2053/secretpath/panel/api/inbounds/list",
        )
        self.assertEqual(security.join_base_url("https://host", "api/user"), "https://host/api/user")


if __name__ == "__main__":
    unittest.main()
