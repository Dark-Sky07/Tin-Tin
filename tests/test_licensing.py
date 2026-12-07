import time
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app import licensing
from app.config import settings
from app.database import License, SessionLocal
from tests.helpers import temp_db


def _pub_pem(priv: Ed25519PrivateKey) -> str:
    return priv.public_key().public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    ).decode()


class LicensingTests(unittest.TestCase):
    def setUp(self):
        self.priv = Ed25519PrivateKey.generate()
        self.other_priv = Ed25519PrivateKey.generate()
        self._orig_pub = settings.LICENSE_PUBLIC_KEY
        self._orig_srv = settings.LICENSE_SERVER_URL
        self._orig_instance = settings.INSTANCE_ID
        settings.LICENSE_PUBLIC_KEY = _pub_pem(self.priv)
        settings.LICENSE_SERVER_URL = ""
        settings.INSTANCE_ID = "test-instance-1"

    def tearDown(self):
        settings.LICENSE_PUBLIC_KEY = self._orig_pub
        settings.LICENSE_SERVER_URL = self._orig_srv
        settings.INSTANCE_ID = self._orig_instance

    def _token(self, priv=None, **overrides):
        now = int(time.time())
        payload = {
            "v": 1,
            "lid": "LIC-TEST-1",
            "edition": "VIP",
            "issued_at": now - 10,
            "expires_at": now + 3600,
            "features": ["*"],
        }
        payload.update(overrides)
        return licensing.sign_license(payload, priv or self.priv)

    def test_placeholder_tnt_key_rejected_fail_closed(self):
        with temp_db():
            ok, msg = licensing.activate_license("TNT-ABCDEF-123456-ABCDEF1234")
            self.assertFalse(ok)
            self.assertEqual(licensing.get_edition(), licensing.Edition.FREE)
            self.assertFalse(licensing.is_vip())

    def test_activation_fails_closed_without_any_verifier(self):
        settings.LICENSE_PUBLIC_KEY = ""
        with temp_db():
            ok, msg = licensing.activate_license(self._token())
            self.assertFalse(ok)
            self.assertIn("LICENSE_PUBLIC_KEY", msg)
            self.assertEqual(licensing.get_edition(), licensing.Edition.FREE)

    def test_valid_signed_token_activates_vip_and_preserves_case(self):
        with temp_db():
            token = self._token()
            ok, msg = licensing.activate_license(token)
            self.assertTrue(ok, msg)
            self.assertTrue(licensing.is_vip())
            self.assertTrue(licensing.has_feature("multi_panel"))
            info = licensing.get_license_info()
            self.assertEqual(info["edition"], "VIP")
            self.assertEqual(info["license_id"], "LIC-TEST-1")
            self.assertIsNone(info["key"])

    def test_wrong_signer_rejected(self):
        with temp_db():
            ok, msg = licensing.activate_license(self._token(priv=self.other_priv))
            self.assertFalse(ok)
            self.assertIn("امضا", msg)
            self.assertFalse(licensing.is_vip())

    def test_tampered_payload_rejected(self):
        with temp_db():
            token = self._token()
            head, body, sig = token.split(".")
            tampered = self._token(expires_at=int(time.time()) + 999999).split(".")[1]
            ok, _ = licensing.activate_license(f"{head}.{tampered}.{sig}")
            self.assertFalse(ok)
            self.assertFalse(licensing.is_vip())

    def test_expired_token_rejected_and_revokes_active_status(self):
        with temp_db():
            ok, _ = licensing.activate_license(self._token())
            self.assertTrue(ok)
            # Simulate expiry by passing `now` past expiry to offline verifier
            future = datetime.now(timezone.utc) + timedelta(hours=2)
            with self.assertRaises(licensing.LicenseValidationError):
                licensing.verify_offline_token(self._token(), now=future)
            # Also direct expired token cannot activate
            expired = self._token(issued_at=1000, expires_at=2000)
            ok2, _ = licensing.activate_license(expired)
            self.assertFalse(ok2)

    def test_tampered_db_row_cannot_grant_vip(self):
        with temp_db():
            self.assertTrue(licensing.activate_license(self._token())[0])
            db = SessionLocal()
            try:
                # Forge a row like an attacker with DB write access extending expiry
                row = db.query(License).first()
                row.expire_at = datetime(2099, 1, 1)
                db.commit()
            finally:
                db.close()
            with patch.object(licensing, "_utcnow", return_value=datetime.now(timezone.utc) + timedelta(hours=2)):
                # Offline signature still carries the original 1h expiry inside signed payload
                self.assertEqual(licensing.get_edition(), licensing.Edition.FREE)

    def test_hwid_binding_enforced(self):
        with temp_db():
            token = self._token(hwid="a" * 32)
            ok, msg = licensing.activate_license(token)
            self.assertFalse(ok)
            self.assertIn("HWID", msg)
            matching = self._token(hwid=licensing.get_hwid())
            ok2, msg2 = licensing.activate_license(matching)
            self.assertTrue(ok2, msg2)
            self.assertTrue(licensing.is_vip())

    def test_feature_subset_enforced(self):
        with temp_db():
            token = self._token(features=["multi_panel", "zarinpal"])
            self.assertTrue(licensing.activate_license(token)[0])
            self.assertTrue(licensing.has_feature("multi_panel"))
            self.assertFalse(licensing.has_feature("broadcast"))
            self.assertTrue(licensing.has_feature("basic_buy"))

    def test_legacy_db_row_without_signature_is_free(self):
        with temp_db():
            db = SessionLocal()
            try:
                db.add(License(
                    key="TNT-AAAAAA-BBBBBB-CCCCCCCCCC",
                    expire_at=datetime(2099, 1, 1),
                    is_active=True,
                ))
                db.commit()
            finally:
                db.close()
            self.assertEqual(licensing.get_edition(), licensing.Edition.FREE)

    def test_server_mode_rejects_non_https(self):
        settings.LICENSE_SERVER_URL = "http://evil.example.com/verify"
        with temp_db():
            ok, msg = licensing.activate_license("opaque-key")
            self.assertFalse(ok)
            self.assertIn("HTTPS", msg)


if __name__ == "__main__":
    unittest.main()
