import contextlib
import logging
import time

from sqlalchemy import create_engine
from sqlalchemy.pool import StaticPool

logging.getLogger("alembic").setLevel(logging.WARNING)

from app import database as db_mod


@contextlib.contextmanager
def temp_db(run_migrations: bool = True):
    """Bind the shared SessionLocal to an isolated in-memory SQLite database."""
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    orig_bind = db_mod.SessionLocal.kw.get("bind")
    db_mod.SessionLocal.configure(bind=engine)
    try:
        if run_migrations:
            from app.migrations import run_migrations as _run
            _run(engine)
        else:
            db_mod.Base.metadata.create_all(bind=engine)
        yield engine
    finally:
        db_mod.SessionLocal.configure(bind=orig_bind)
        engine.dispose()


@contextlib.contextmanager
def license_env(vip: bool = True):
    """Install a temporary Ed25519 verifier key and (if vip) activate a signed VIP token."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from app import licensing
    from app.config import settings

    priv = Ed25519PrivateKey.generate()
    pub_pem = priv.public_key().public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    ).decode()
    orig = (settings.LICENSE_PUBLIC_KEY, settings.LICENSE_SERVER_URL, settings.INSTANCE_ID)
    settings.LICENSE_PUBLIC_KEY = pub_pem
    settings.LICENSE_SERVER_URL = ""
    settings.INSTANCE_ID = "test-instance"
    try:
        if vip:
            now = int(time.time())
            token = licensing.sign_license({
                "v": 1, "lid": f"LIC-{now}-{id(priv)}", "edition": "VIP",
                "issued_at": now - 10, "expires_at": now + 3600, "features": ["*"],
            }, priv)
            ok, msg = licensing.activate_license(token)
            if not ok:
                raise AssertionError(f"Failed to activate test VIP license: {msg}")
        yield priv
    finally:
        settings.LICENSE_PUBLIC_KEY, settings.LICENSE_SERVER_URL, settings.INSTANCE_ID = orig
