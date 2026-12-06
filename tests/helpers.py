import contextlib
import logging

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
