import unittest

from app.database import Payment, Plan, SessionLocal, get_or_create_user
from app.services.receipts import normalize_reference, reject_payment, submit_receipt
from app.services.sales import confirm_payment, create_pending_payment
from tests.helpers import license_env, temp_db


class ReceiptTests(unittest.TestCase):
    def setUp(self):
        self._db = temp_db()
        self._db.__enter__()
        self._lic = license_env(vip=True)
        self._lic.__enter__()
        get_or_create_user(2001, "u1", "User1")
        get_or_create_user(2002, "u2", "User2")

    def tearDown(self):
        self._lic.__exit__(None, None, None)
        self._db.__exit__(None, None, None)

    def test_reference_normalization(self):
        self.assertEqual(normalize_reference("card_simple", "۱۲۳۴۵۶۷۸"), "bank:12345678")
        self.assertEqual(normalize_reference("card_simple", "1234 5678"), "bank:12345678")
        self.assertIsNone(normalize_reference("card_simple", "00000000"))
        self.assertIsNone(normalize_reference("card_simple", "123"))
        tx = "A" * 64
        self.assertEqual(
            normalize_reference("crypto_manual", f"https://tronscan.org/#/transaction/{tx}"),
            f"trx:{'a' * 64}",
        )
        self.assertIsNone(normalize_reference("crypto_manual", "0x1234"))

    def test_duplicate_forwarded_image_detected_by_file_unique_id(self):
        p1 = create_pending_payment(2001, "card_simple", 50_000)
        p2 = create_pending_payment(2002, "card_simple", 50_000)
        r1 = submit_receipt(p1, 2001, file_id="file_A", unique_id="uniq_A", receipt_type="photo")
        self.assertTrue(r1.ok)
        # Forwarded photo has same file_unique_id (and usually same file_id, but test different file_id too)
        r2 = submit_receipt(p2, 2002, file_id="file_B", unique_id="uniq_A", receipt_type="photo")
        self.assertFalse(r2.ok)
        self.assertEqual(r2.duplicate_of, p1)

    def test_unverified_ref_does_not_burn_unique_provider_ref_until_approval(self):
        p1 = create_pending_payment(2001, "card_simple", 50_000)
        r1 = submit_receipt(p1, 2001, file_id="f1", unique_id="u1", receipt_type="photo", reference="12345678")
        self.assertTrue(r1.ok)
        db = SessionLocal()
        try:
            row = db.get(Payment, p1)
            self.assertIsNone(row.provider_ref, "unapproved manual ref must not occupy unique provider_ref index")
            self.assertEqual(row.status, "awaiting_review")
            self.assertEqual(row.extra["manual_ref"], "bank:12345678")
        finally:
            db.close()

        p2 = create_pending_payment(2002, "card_simple", 50_000)
        r2 = submit_receipt(p2, 2002, reference="12345678")
        self.assertFalse(r2.ok)
        self.assertEqual(r2.duplicate_of, p1)

        settle = confirm_payment(p1, reviewed_by=999)
        self.assertTrue(settle.changed)
        db = SessionLocal()
        try:
            row = db.get(Payment, p1)
            self.assertEqual(row.provider_ref, "bank:12345678")
            self.assertEqual(row.reviewed_by, 999)
        finally:
            db.close()

    def test_reject_records_audit_and_blocks_double_review(self):
        p1 = create_pending_payment(2001, "card_simple", 75_000)
        submit_receipt(p1, 2001, file_id="f1", unique_id="u1", receipt_type="photo", reference="99887766")
        ok, msg, uid = reject_payment(p1, admin_id=777, reason="مبلغ واریزی مطابقت ندارد")
        self.assertTrue(ok, msg)
        self.assertEqual(uid, 2001)
        db = SessionLocal()
        try:
            row = db.get(Payment, p1)
            self.assertEqual(row.status, "failed")
            self.assertEqual(row.reviewed_by, 777)
            self.assertEqual(row.reject_reason, "مبلغ واریزی مطابقت ندارد")
        finally:
            db.close()
        # Cannot settle or re-reject a rejected payment
        settle = confirm_payment(p1, reviewed_by=777)
        self.assertFalse(settle.changed)
        ok2, _, _ = reject_payment(p1, admin_id=777)
        self.assertFalse(ok2)

    def test_cannot_submit_receipt_for_other_users_payment(self):
        p1 = create_pending_payment(2001, "card_simple", 50_000)
        res = submit_receipt(p1, 2002, file_id="f", unique_id="u", receipt_type="photo")
        self.assertFalse(res.ok)

    def test_rejected_payment_frees_tracking_code_for_legitimate_resubmission(self):
        p1 = create_pending_payment(2001, "card_simple", 50_000)
        submit_receipt(p1, 2001, reference="55554444")
        reject_payment(p1, admin_id=1, reason="رسید خوانا نیست")
        p2 = create_pending_payment(2001, "card_simple", 50_000)
        res = submit_receipt(p2, 2001, reference="55554444")
        self.assertTrue(res.ok, res.message)


if __name__ == "__main__":
    unittest.main()
