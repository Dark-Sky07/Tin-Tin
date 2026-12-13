"""Encrypted SQLite online backup & verified atomic restore.

Format: b"TNTBACKUP1::" + Fernet(encrypted SQLite bytes)
Key source:
  - BACKUP_PASSWORD / BACKUP_KEY env if set (recommended so off-site backups can be
    restored even if the server is lost), otherwise derived from SECRET_ENCRYPTION_KEY
    via HKDF-SHA256 with a distinct salt/info domain.
"""
import base64
import io
import logging
import os
import sqlite3
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from app.config import settings

log = logging.getLogger(__name__)

MAGIC = b"TNTBACKUP1::"
SQLITE_HEADER = b"SQLite format 3\x00"


def _sqlite_path() -> Path:
    url = settings.DATABASE_URL or ""
    if not url.startswith("sqlite"):
        raise RuntimeError("SQLite backup only supports sqlite DATABASE_URL")
    path = url.replace("sqlite:///", "", 1)
    if path in (":memory:", ""):
        raise RuntimeError("Cannot file-backup an in-memory database")
    return Path(path).expanduser().resolve()


def _backup_passphrase(passphrase: str | None = None) -> str:
    """Explicit passphrase wins over environment (lets callers pin a key deterministically)."""
    if passphrase is not None and passphrase.strip():
        return passphrase.strip()
    return os.getenv("BACKUP_PASSWORD", "").strip() or os.getenv("BACKUP_KEY", "").strip()


def _backup_fernet(passphrase: str | None = None) -> Fernet:
    raw = _backup_passphrase(passphrase)
    if raw:
        try:
            # Allow a raw 32-byte urlsafe-b64 Fernet key
            Fernet(raw.encode("ascii"))
            return Fernet(raw.encode("ascii"))
        except Exception:
            secret = raw.encode("utf-8")
    else:
        from app.utils.security import SecretCipher
        material = settings.SECRET_ENCRYPTION_KEY.strip()
        if not material:
            key_file = Path(settings.SECRETS_DIR) / "fernet.key"
            if key_file.exists():
                material = key_file.read_text(encoding="utf-8").strip()
        if not material:
            raise RuntimeError("هیچ کلید رمزنگاری (SECRET_ENCRYPTION_KEY یا فایل کلید) برای بکاپ موجود نیست.")
        secret = SecretCipher._normalize_key(material)
    derived = HKDF(
        algorithm=hashes.SHA256(), length=32,
        salt=b"tintin-backup-v1", info=b"sqlite-backup-encryption",
    ).derive(secret)
    return Fernet(base64.urlsafe_b64encode(derived))


def backup_directory() -> Path:
    """Resolve the backup folder the same way for the writer and the health check."""
    from app.database import get_setting

    configured = (get_setting("backup_dir", "") or "").strip()
    return Path(configured or settings.BACKUP_DIR or "./backups")


def _clear_sidecars(path: Path) -> None:
    """Drop -wal / -shm / -journal next to a database file.

    The app runs SQLite in WAL mode, where the main file can lag behind the log.
    Replacing the main file while a stale log survives lets SQLite replay old pages
    on top of the new file, which silently corrupts the restored database.
    """
    for suffix in ("-wal", "-shm", "-journal"):
        side = Path(str(path) + suffix)
        try:
            side.unlink(missing_ok=True)
        except OSError as exc:          # pragma: no cover - filesystem specific
            log.warning("could not remove %s: %s", side, exc)


def dump_sqlite_bytes(db_path: Path | None = None) -> bytes:
    """Consistent online snapshot using sqlite3.Connection.backup (WAL-safe)."""
    src_path = str(db_path or _sqlite_path())
    if not os.path.exists(src_path):
        raise FileNotFoundError(f"Database file not found: {src_path}")
    try:
        src = sqlite3.connect(f"file:{src_path}?mode=ro", uri=True, timeout=30)
        src.execute("SELECT count(*) FROM sqlite_master").fetchone()
    except sqlite3.OperationalError as exc:
        # In WAL mode a read-only connection still needs to create -shm; if that is
        # impossible (read-only directory) retry read-write so backups keep working.
        log.warning("read-only snapshot unavailable (%s); retrying read-write", exc)
        src = sqlite3.connect(src_path, timeout=30)
    mem = sqlite3.connect(":memory:")
    try:
        src.backup(mem)
        # Serialize via temp file (Python 3.11 has Connection.serialize)
        if hasattr(mem, "serialize"):
            data = mem.serialize()
        else:
            with tempfile.NamedTemporaryFile(delete=False) as tf:
                tmp = tf.name
            try:
                dst = sqlite3.connect(tmp)
                mem.backup(dst)
                dst.close()
                data = Path(tmp).read_bytes()
            finally:
                if os.path.exists(tmp):
                    os.unlink(tmp)
        if not data.startswith(SQLITE_HEADER):
            raise RuntimeError("Snapshot is not a valid SQLite database")
        return data
    finally:
        mem.close()
        src.close()


def create_encrypted_backup(db_path: Path | None = None, passphrase: str | None = None) -> tuple[io.BytesIO, str]:
    data = dump_sqlite_bytes(db_path)
    token = _backup_fernet(passphrase).encrypt(data)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    buf = io.BytesIO(MAGIC + token)
    buf.seek(0)
    buf.name = f"tintin_backup_{stamp}.tntbak"
    return buf, buf.name


def write_encrypted_backup(dest_dir: Path, db_path: Path | None = None, passphrase: str | None = None) -> Path:
    """Write a backup atomically.

    A half-written .tntbak (disk full, process killed) would otherwise sit there with a
    valid-looking name, and rotation could later delete a good backup in its favour.
    """
    dest_dir.mkdir(parents=True, exist_ok=True)
    buf, filename = create_encrypted_backup(db_path, passphrase)
    out = dest_dir / filename
    fd, tmp_name = tempfile.mkstemp(dir=str(dest_dir), prefix=".partial-", suffix=".tntbak")
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(buf.getvalue())
            fh.flush()
            os.fsync(fh.fileno())
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, out)
    finally:
        if tmp.exists():
            tmp.unlink(missing_ok=True)
    return out


def decrypt_backup(encrypted: bytes, passphrase: str | None = None) -> bytes:
    if encrypted.startswith(MAGIC):
        encrypted = encrypted[len(MAGIC):]
    try:
        raw = _backup_fernet(passphrase).decrypt(encrypted)
    except InvalidToken as exc:
        raise ValueError("کلید رمزگشایی بکاپ نادرست است یا فایل خراب شده است.") from exc
    if not raw.startswith(SQLITE_HEADER):
        raise ValueError("محتوای بکاپ یک دیتابیس SQLite معتبر نیست.")
    return raw


def restore_encrypted_backup(encrypted: bytes, target_path: Path | None = None, passphrase: str | None = None) -> Path:
    """Verify integrity (PRAGMA integrity_check) before atomically replacing the DB file."""
    raw = decrypt_backup(encrypted, passphrase)
    target = (target_path or _sqlite_path()).resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=str(target.parent), delete=False, suffix=".restore.db") as tf:
        tf.write(raw)
        tmp_path = Path(tf.name)
    try:
        conn = sqlite3.connect(str(tmp_path))
        try:
            res = conn.execute("PRAGMA integrity_check").fetchone()
            if not res or res[0] != "ok":
                raise ValueError(f"بررسی سلامت دیتابیس بکاپ ناموفق بود: {res}")
        finally:
            conn.close()
        # Keep a pre-restore safety copy
        if target.exists():
            safety = target.with_suffix(target.suffix + ".before_restore")
            safety.write_bytes(target.read_bytes())
        _clear_sidecars(target)
        os.replace(tmp_path, target)
        _clear_sidecars(target)
        try:
            os.chmod(target, 0o600)
        except OSError:
            pass
        return target
    finally:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)


def rotate_backups(dest_dir: Path, keep: int = 7) -> int:
    """Keep the newest `keep` backups (never fewer than one)."""
    files = sorted(
        (p for p in dest_dir.glob("tintin_backup_*.tntbak") if p.is_file()),
        key=lambda p: p.stat().st_mtime, reverse=True,
    )
    removed = 0
    for old in files[max(1, keep):]:
        try:
            old.unlink()
            removed += 1
        except OSError as exc:
            log.warning("could not delete old backup %s: %s", old, exc)
    return removed
