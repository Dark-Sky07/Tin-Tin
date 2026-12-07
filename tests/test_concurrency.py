"""Adversarial tests: two workers racing on the same money paths.

These are the failures that cost real money and are invisible to sequential
tests: double settlement, double refund, and read-modify-write balance updates
that lose an increment when two requests land together.
"""
import threading
import unittest

import contextlib
import tempfile

from sqlalchemy import create_engine

from app import database as db_mod
from app.database import (
    Order, Payment, Plan, SessionLocal, Transaction, User, get_or_create_user,
)
from app.services.orders import compensate_order
from app.services.sales import confirm_payment, create_pending_payment
from tests.helpers import license_env


@contextlib.contextmanager
def file_db():
    """A file-backed SQLite DB: each thread gets its own connection, so races are real.

    The shared in-memory helper (StaticPool) hands every session the *same* DBAPI
    connection, which serialises everything and hides concurrency bugs.
    """
    tmp = tempfile.mkdtemp(prefix="tintin-conc-")
    engine = create_engine(
        f"sqlite:///{tmp}/conc.db",
        connect_args={"check_same_thread": False, "timeout": 20},
    )
    # Match production: the app enables these per connection (see app/database.py).
    from sqlalchemy import event

    @event.listens_for(engine, "connect")
    def _pragmas(dbapi_connection, _record):
        cur = dbapi_connection.cursor()
        cur.execute("PRAGMA foreign_keys=ON")
        cur.execute("PRAGMA busy_timeout=20000")
        cur.close()
    orig = db_mod.SessionLocal.kw.get("bind")
    db_mod.SessionLocal.configure(bind=engine)
    try:
        from app.migrations import run_migrations
        run_migrations(engine)
        yield engine
    finally:
        db_mod.SessionLocal.configure(bind=orig)
        engine.dispose()


class ConcurrentSettlementTests(unittest.TestCase):
    """A payment must settle exactly once even when two threads race."""

    def setUp(self):
        self.ctx = file_db()
        self.ctx.__enter__()
        self.lic = license_env(vip=True)
        self.lic.__enter__()
        get_or_create_user(7701, "racer", "Racer")
        db = SessionLocal()
        try:
            db.add(Plan(name="Race", price=100_000, days=30, traffic_gb=10, is_active=True))
            db.commit()
            self.plan_id = db.query(Plan).filter(Plan.name == "Race").one().id
        finally:
            db.close()

    def tearDown(self):
        self.lic.__exit__(None, None, None)
        self.ctx.__exit__(None, None, None)

    def _wallet_payment(self, amount: int = 100_000) -> int:
        return create_pending_payment(7701, "card", amount, {"plan_id": self.plan_id})

    def test_two_threads_settle_a_payment_once(self):
        pid = self._wallet_payment()
        results = []
        barrier = threading.Barrier(2, timeout=10)

        def worker():
            barrier.wait()
            try:
                results.append(confirm_payment(pid, ref_number="dup-ref").changed)
            except Exception as exc:  # noqa: BLE001 - recording what happened is the point
                results.append(f"error: {type(exc).__name__}")

        threads = [threading.Thread(target=worker) for _ in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=20)

        db = SessionLocal()
        try:
            pay = db.get(Payment, pid)
            self.assertEqual(pay.status, "paid")
            self.assertEqual(db.query(Order).filter(Order.payment_id == pid).count(), 1,
                             "a raced settlement must not create two orders")
            charges = db.query(Transaction).filter(Transaction.type == "purchase_external").count()
            self.assertLessEqual(charges, 1, "a raced settlement must not double-charge")
            self.assertEqual(results.count(True), 1, f"exactly one worker must win: {results}")
        finally:
            db.close()

    def test_concurrent_wallet_topups_do_not_lose_an_increment(self):
        """Two credits landing together must both be counted (no lost update)."""
        from app.services.sales import add_balance

        db = SessionLocal()
        try:
            user = db.query(User).filter(User.telegram_id == 7701).one()
            user.balance = 0.0
            db.commit()
        finally:
            db.close()

        barrier = threading.Barrier(2, timeout=10)

        def credit():
            barrier.wait()
            add_balance(7701, 50_000, type_="charge", description="race top-up")

        threads = [threading.Thread(target=credit) for _ in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=20)

        db = SessionLocal()
        try:
            balance = db.query(User).filter(User.telegram_id == 7701).one().balance
            self.assertAlmostEqual(balance, 100_000, places=2,
                                   msg=f"lost update: balance={balance} instead of 100000")
        finally:
            db.close()


class ConcurrentRefundTests(unittest.TestCase):
    def setUp(self):
        self.ctx = file_db()
        self.ctx.__enter__()
        self.lic = license_env(vip=True)
        self.lic.__enter__()
        get_or_create_user(7702, "refundee", "Refundee")
        db = SessionLocal()
        try:
            db.add(Plan(name="Ref", price=80_000, days=30, traffic_gb=5, is_active=True))
            db.commit()
            plan_id = db.query(Plan).filter(Plan.name == "Ref").one().id
        finally:
            db.close()
        self.pid = create_pending_payment(7702, "card", 80_000, {"plan_id": plan_id})
        settle = confirm_payment(self.pid, ref_number="refund-ref")
        self.assertTrue(settle.changed)
        self.oid = settle.order_id

    def tearDown(self):
        self.lic.__exit__(None, None, None)
        self.ctx.__exit__(None, None, None)

    def test_double_refund_is_impossible(self):
        db = SessionLocal()
        try:
            order = db.get(Order, self.oid)
            order.status = "failed"
            db.commit()
        finally:
            db.close()

        barrier = threading.Barrier(2, timeout=10)
        outcomes = []

        def refund():
            barrier.wait()
            outcomes.append(compensate_order(self.oid, reason="race"))

        threads = [threading.Thread(target=refund) for _ in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=20)

        db = SessionLocal()
        try:
            refunds = db.query(Transaction).filter(Transaction.type == "refund").count()
            self.assertEqual(refunds, 1, "a raced refund must credit the wallet only once")
            self.assertEqual(outcomes.count(True), 1, outcomes)
        finally:
            db.close()


if __name__ == "__main__":
    unittest.main()


class SqliteIntegrityTests(unittest.TestCase):
    """SQLite defaults to foreign_keys=OFF, which silently allows orphaned rows."""

    def setUp(self):
        self.ctx = file_db()
        self.engine = self.ctx.__enter__()

    def tearDown(self):
        self.ctx.__exit__(None, None, None)

    def test_foreign_keys_are_enforced(self):
        from sqlalchemy import text

        with self.engine.connect() as conn:
            self.assertEqual(conn.execute(text("PRAGMA foreign_keys")).scalar(), 1,
                             "PRAGMA foreign_keys must be ON for the production engine")

    def test_foreign_keys_reject_an_orphan_row(self):
        from sqlalchemy import text

        with self.engine.connect() as conn:
            with self.assertRaises(Exception):
                conn.execute(text(
                    "INSERT INTO user_configs (user_id, panel_id, panel_username, plan_name) "
                    "VALUES (99999999, 99999999, 'nobody', 'ghost')"
                ))
