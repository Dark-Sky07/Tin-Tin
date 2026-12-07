"""Alembic-backed schema migrations with automatic baseline stamping for v1.0.0 DBs."""
import logging
from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import inspect
from sqlalchemy.engine import Engine

logger = logging.getLogger(__name__)

BASELINE_REVISION = "0001_baseline"


def _alembic_config(database_url: str) -> Config:
    root = Path(__file__).resolve().parent.parent
    cfg = Config(str(root / "alembic.ini"))
    cfg.set_main_option("script_location", str(root / "alembic"))
    cfg.set_main_option("sqlalchemy.url", database_url)
    return cfg


def run_migrations(engine: Engine) -> None:
    """Upgrade database to head.

    Fresh databases run 0001 -> head. Databases created by v1.0.0 (`create_all`,
    no alembic_version table) are stamped at the v1.0.0 baseline first, then
    upgraded through subsequent revisions.
    """
    cfg = _alembic_config(engine.url.render_as_string(hide_password=False))
    with engine.begin() as conn:
        inspector = inspect(conn)
        tables = set(inspector.get_table_names())
    if tables and "alembic_version" not in tables:
        if "users" in tables and "panels" in tables:
            logger.info("Existing pre-Alembic schema detected; stamping baseline %s", BASELINE_REVISION)
            with engine.begin() as conn:
                cfg.attributes["connection"] = conn
                command.stamp(cfg, BASELINE_REVISION)
        else:
            logger.warning("Unknown existing tables without alembic_version: %s", sorted(tables))
    with engine.begin() as conn:
        cfg.attributes["connection"] = conn
        command.upgrade(cfg, "head")
    logger.info("Database schema is at Alembic head")
