import logging
import os
import re
import secrets
import shutil
import sqlite3
import string
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

from werkzeug.security import generate_password_hash

import config

logger = logging.getLogger("sayim")

_BACKUP_RE = re.compile(r"^sayim_\d{8}_\d{6}(?:_\d{1,3})?\.db$")
_BACKUP_LOCK = threading.Lock()


def backup_sort_key(name: str):
    return (name[:21], int(name[22:-3]) if len(name) > 24 else 0)


_backup_sort_key = backup_sort_key

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT UNIQUE NOT NULL,
    full_name TEXT,
    password_hash TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('admin','yetkili','sayimci')),
    active INTEGER NOT NULL DEFAULT 1,
    must_change_password INTEGER NOT NULL DEFAULT 0,
    failed_logins INTEGER NOT NULL DEFAULT 0,
    locked_until TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);

CREATE TABLE IF NOT EXISTS tokens (
    token TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id),
    expires_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS products (
    key TEXT PRIMARY KEY,                -- GTIN-14 veya iç barkod
    name TEXT,
    kind TEXT NOT NULL DEFAULT 'urun',   -- ilac | urun
    grp TEXT,
    company TEXT,
    price REAL CHECK (price IS NULL OR price >= 0),
    price_updated_at TEXT,
    reg_type TEXT NOT NULL DEFAULT 'normal', -- normal | kirmizi | yesil | mor | turuncu | kontrole_tabi
    cold_chain INTEGER NOT NULL DEFAULT 0,   -- 0 | 1 (+2/+8 C soğuk zincir)
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);

CREATE TABLE IF NOT EXISTS product_barcodes (
    barcode TEXT PRIMARY KEY,            -- alternatif barkod
    key TEXT NOT NULL REFERENCES products(key) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS pharmacies (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    district TEXT NOT NULL,
    pharmacist_name TEXT NOT NULL,
    phone TEXT NOT NULL,
    gln TEXT,
    address TEXT,
    note TEXT,
    active INTEGER NOT NULL DEFAULT 1,
    created_by INTEGER REFERENCES users(id),
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);

CREATE TABLE IF NOT EXISTS stock_imports (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    source_file TEXT,
    pharmacy_id INTEGER REFERENCES pharmacies(id),
    created_by INTEGER REFERENCES users(id),
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);

CREATE TABLE IF NOT EXISTS stock_items (
    import_id INTEGER NOT NULL REFERENCES stock_imports(id) ON DELETE CASCADE,
    key TEXT NOT NULL,
    name TEXT,
    qty INTEGER NOT NULL DEFAULT 0 CHECK (qty >= 0),
    PRIMARY KEY (import_id, key)
);

CREATE TABLE IF NOT EXISTS count_sessions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'acik' CHECK (status IN ('acik','kilitli','kapali')),
    stock_import_id INTEGER REFERENCES stock_imports(id),
    pharmacy_id INTEGER REFERENCES pharmacies(id),
    blind_mode INTEGER NOT NULL DEFAULT 0,   -- 0: standart | 1: çift kör sayım
    note TEXT,
    created_by INTEGER REFERENCES users(id),
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    closed_at TEXT
);

CREATE TABLE IF NOT EXISTS session_users (
    session_id INTEGER NOT NULL REFERENCES count_sessions(id) ON DELETE CASCADE,
    user_id INTEGER NOT NULL REFERENCES users(id),
    area TEXT,                            -- bölge/raf (isteğe bağlı)
    count_pass INTEGER NOT NULL DEFAULT 1 CHECK (count_pass IN (1, 2)),
    PRIMARY KEY (session_id, user_id)
);

CREATE TABLE IF NOT EXISTS count_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id INTEGER NOT NULL REFERENCES count_sessions(id) ON DELETE CASCADE,
    user_id INTEGER NOT NULL REFERENCES users(id),
    key TEXT NOT NULL,
    kind TEXT NOT NULL,
    serial TEXT,
    lot TEXT,
    expiry TEXT,
    qty INTEGER NOT NULL DEFAULT 1 CHECK (qty >= 1),
    raw TEXT,
    area TEXT,
    count_pass INTEGER NOT NULL DEFAULT 1 CHECK (count_pass IN (1, 2)),
    client_uuid TEXT,                     -- çevrimdışı gönderimde çift kaydı önler
    deleted INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);

-- Aynı oturum ve turda aynı ilaç serisi yalnızca bir kez (silinmemiş kayıtlar için)
CREATE UNIQUE INDEX IF NOT EXISTS ux_count_serial
    ON count_items(session_id, count_pass, key, serial)
    WHERE serial IS NOT NULL AND deleted = 0;

CREATE UNIQUE INDEX IF NOT EXISTS ux_count_client_uuid
    ON count_items(session_id, client_uuid) WHERE client_uuid IS NOT NULL;

CREATE UNIQUE INDEX IF NOT EXISTS ux_pharmacies_gln
    ON pharmacies(gln) WHERE gln IS NOT NULL AND gln <> '';

CREATE INDEX IF NOT EXISTS ix_count_session_key ON count_items(session_id, key);
CREATE INDEX IF NOT EXISTS ix_count_session_user ON count_items(session_id, user_id, deleted);
CREATE INDEX IF NOT EXISTS ix_sessions_pharmacy ON count_sessions(pharmacy_id);
CREATE INDEX IF NOT EXISTS ix_imports_pharmacy ON stock_imports(pharmacy_id);
CREATE INDEX IF NOT EXISTS ix_tokens_expires ON tokens(expires_at);
CREATE INDEX IF NOT EXISTS ix_tokens_user ON tokens(user_id);
CREATE INDEX IF NOT EXISTS ix_products_name ON products(name);
CREATE INDEX IF NOT EXISTS ix_products_kind ON products(kind);
CREATE INDEX IF NOT EXISTS ix_product_barcodes_key ON product_barcodes(key);
CREATE INDEX IF NOT EXISTS ix_count_session_del_created ON count_items(session_id, deleted, created_at);
CREATE INDEX IF NOT EXISTS ix_count_created_del ON count_items(created_at, deleted);
CREATE INDEX IF NOT EXISTS ix_sessions_status ON count_sessions(status);
CREATE INDEX IF NOT EXISTS ix_sessions_stock_import ON count_sessions(stock_import_id);
CREATE INDEX IF NOT EXISTS ix_count_session_del_key ON count_items(session_id, deleted, key);
CREATE INDEX IF NOT EXISTS ix_count_session_del_expiry ON count_items(session_id, deleted, expiry) WHERE expiry IS NOT NULL;
CREATE INDEX IF NOT EXISTS ix_count_session_del_area ON count_items(session_id, deleted, area);
CREATE INDEX IF NOT EXISTS ix_count_user ON count_items(user_id);
CREATE INDEX IF NOT EXISTS ix_session_users_user ON session_users(user_id);

CREATE TABLE IF NOT EXISTS session_zones (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id INTEGER NOT NULL REFERENCES count_sessions(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'bekliyor' CHECK (status IN ('bekliyor','sayiliyor','tamamlandi')),
    completed_by INTEGER REFERENCES users(id),
    completed_at TEXT,
    sort_order INTEGER NOT NULL DEFAULT 0,
    UNIQUE(session_id, name)
);

CREATE INDEX IF NOT EXISTS ix_zones_session ON session_zones(session_id);

CREATE TABLE IF NOT EXISTS recount_tasks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id INTEGER NOT NULL REFERENCES count_sessions(id) ON DELETE CASCADE,
    key TEXT NOT NULL,
    expected_stock INTEGER,
    snapshot_counted INTEGER NOT NULL DEFAULT 0,
    hint_areas TEXT,
    note TEXT,
    status TEXT NOT NULL DEFAULT 'bekliyor' CHECK (status IN ('bekliyor','kontrol_edildi')),
    checked_qty INTEGER,
    checked_note TEXT,
    checked_by INTEGER REFERENCES users(id),
    checked_at TEXT,
    created_by INTEGER REFERENCES users(id),
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    UNIQUE(session_id, key)
);

CREATE INDEX IF NOT EXISTS ix_recount_session ON recount_tasks(session_id, status);

CREATE TABLE IF NOT EXISTS blind_resolutions (
    session_id INTEGER NOT NULL REFERENCES count_sessions(id) ON DELETE CASCADE,
    key TEXT NOT NULL,
    resolved_qty INTEGER NOT NULL CHECK (resolved_qty >= 0),
    note TEXT,
    resolved_by INTEGER REFERENCES users(id),
    resolved_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    PRIMARY KEY (session_id, key)
);

CREATE TABLE IF NOT EXISTS session_signatures (
    session_id INTEGER NOT NULL REFERENCES count_sessions(id) ON DELETE CASCADE,
    role_key TEXT NOT NULL CHECK (role_key IN ('sorumlu','eczaci','denetci')),
    signer_name TEXT NOT NULL,
    signer_title TEXT,
    signature_data TEXT NOT NULL,
    record_hash TEXT NOT NULL,
    signed_by INTEGER REFERENCES users(id),
    signed_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    PRIMARY KEY (session_id, role_key)
);

CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER,
    action TEXT NOT NULL,
    detail TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);

CREATE INDEX IF NOT EXISTS ix_audit_created ON audit_log(created_at);
CREATE INDEX IF NOT EXISTS ix_audit_action_id ON audit_log(action, id);
"""


def connect(isolation_level: str | None = ""):
    conn = sqlite3.connect(config.DB_PATH, timeout=30, isolation_level=isolation_level)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA synchronous = NORMAL")
    conn.execute("PRAGMA busy_timeout = 30000")
    conn.execute("PRAGMA temp_store = MEMORY")
    conn.execute("PRAGMA cache_size = -16000")
    return conn


@contextmanager
def get_conn(immediate: bool = False):
    if immediate:
        try:
            conn = connect(isolation_level=None)
        except TypeError:
            conn = connect()
            conn.isolation_level = None
    else:
        conn = connect()
    try:
        if immediate:
            conn.execute("BEGIN IMMEDIATE")
        yield conn
        if immediate:
            if conn.in_transaction:
                conn.execute("COMMIT")
        else:
            conn.commit()
    except Exception:
        if immediate:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
        else:
            conn.rollback()
        raise
    finally:
        conn.close()


def audit(conn, user_id, action, detail=""):
    conn.execute("INSERT INTO audit_log(user_id, action, detail) VALUES (?,?,?)",
                 (user_id, action, detail))


def _migrate(conn):
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='index' AND name='ux_count_client_uuid'"
    ).fetchone()
    if row and row["sql"] and "session_id" not in row["sql"]:
        conn.execute("DROP INDEX IF EXISTS ux_count_client_uuid")
        conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS ux_count_client_uuid "
            "ON count_items(session_id, client_uuid) WHERE client_uuid IS NOT NULL"
        )
    for tbl in ("count_sessions", "stock_imports"):
        exists = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (tbl,)
        ).fetchone()
        if exists:
            cols = {r[1] for r in conn.execute(f"PRAGMA table_info({tbl})").fetchall()}
            if "pharmacy_id" not in cols:
                conn.execute(f"ALTER TABLE {tbl} ADD COLUMN pharmacy_id INTEGER REFERENCES pharmacies(id)")
    prod_exists = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='products'"
    ).fetchone()
    if prod_exists:
        pcols = {r[1] for r in conn.execute("PRAGMA table_info(products)").fetchall()}
        for col_name, col_def in (
            ("company", "TEXT"),
            ("price", "REAL"),
            ("price_updated_at", "TEXT"),
            ("reg_type", "TEXT NOT NULL DEFAULT 'normal'"),
            ("cold_chain", "INTEGER NOT NULL DEFAULT 0"),
        ):
            if col_name not in pcols:
                conn.execute(f"ALTER TABLE products ADD COLUMN {col_name} {col_def}")

    sess_exists = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='count_sessions'"
    ).fetchone()
    if sess_exists:
        scols = {r[1] for r in conn.execute("PRAGMA table_info(count_sessions)").fetchall()}
        if "blind_mode" not in scols:
            conn.execute("ALTER TABLE count_sessions ADD COLUMN blind_mode INTEGER NOT NULL DEFAULT 0")

    su_exists = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='session_users'"
    ).fetchone()
    if su_exists:
        sucols = {r[1] for r in conn.execute("PRAGMA table_info(session_users)").fetchall()}
        if "count_pass" not in sucols:
            conn.execute("ALTER TABLE session_users ADD COLUMN count_pass INTEGER NOT NULL DEFAULT 1")

    ci_exists = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='count_items'"
    ).fetchone()
    if ci_exists:
        cicols = {r[1] for r in conn.execute("PRAGMA table_info(count_items)").fetchall()}
        if "count_pass" not in cicols:
            conn.execute("ALTER TABLE count_items ADD COLUMN count_pass INTEGER NOT NULL DEFAULT 1")

    serial_idx = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='index' AND name='ux_count_serial'"
    ).fetchone()
    if serial_idx and serial_idx["sql"] and "count_pass" not in serial_idx["sql"]:
        conn.execute("DROP INDEX IF EXISTS ux_count_serial")

    _migrate_token_hashes(conn)


SCHEMA_VERSION = 3


def _migrate_token_hashes(conn):
    """Düz metin saklanmış eski token'ları siler; kullanıcılar yeniden giriş yapar."""
    exists = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='tokens'"
    ).fetchone()
    if not exists:
        return
    if conn.execute("PRAGMA user_version").fetchone()[0] >= SCHEMA_VERSION:
        return
    conn.execute("DELETE FROM tokens WHERE length(token) <> 64")


def init_db():
    os.makedirs(os.path.dirname(os.path.abspath(config.DB_PATH)), exist_ok=True)
    with get_conn() as conn:
        conn.execute("PRAGMA journal_mode = WAL")
        _migrate(conn)
        conn.executescript(SCHEMA)
        conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        if conn.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 0:
            pwd = secrets.token_urlsafe(9)
            conn.execute(
                "INSERT INTO users(username, full_name, password_hash, role, must_change_password) "
                "VALUES ('admin','Yönetici',?, 'admin', 1)",
                (generate_password_hash(pwd),))
            print("=" * 50)
            print("İLK KURULUM - yönetici hesabı oluşturuldu")
            print("  Kullanıcı : admin")
            print(f"  Şifre     : {pwd}")
            print("  İlk girişte şifre değiştirilecek. Bu şifre bir daha gösterilmez.")
            print("=" * 50)


def create_backup(now_dt: datetime | None = None) -> dict:
    with _BACKUP_LOCK:
        os.makedirs(config.BACKUP_DIR, exist_ok=True)
        ref_dt = now_dt or datetime.now()
        base = f"sayim_{ref_dt:%Y%m%d_%H%M%S}"
        fname = f"{base}.db"
        dst_path = os.path.join(config.BACKUP_DIR, fname)
        suffix = 1
        while os.path.exists(dst_path):
            fname = f"{base}_{suffix}.db"
            dst_path = os.path.join(config.BACKUP_DIR, fname)
            suffix += 1
        tmp_path = f"{dst_path}.{uuid.uuid4().hex[:8]}.tmp"
        src = connect()
        try:
            dst = sqlite3.connect(tmp_path)
            try:
                src.backup(dst)
            finally:
                dst.close()
        finally:
            src.close()
        os.replace(tmp_path, dst_path)
        if now_dt is not None:
            ts = ref_dt.timestamp()
            os.utime(dst_path, (ts, ts))

        keep = max(int(config.BACKUP_KEEP), 1)
        files = sorted(
            (f for f in os.listdir(config.BACKUP_DIR) if _BACKUP_RE.match(f)),
            key=backup_sort_key,
        )
        if len(files) > keep:
            for old in files[:len(files) - keep]:
                try:
                    os.remove(os.path.join(config.BACKUP_DIR, old))
                except OSError:
                    pass

        sync_info = _sync_backup_locked(fname)

        return {
            "filename": fname,
            "size": os.path.getsize(dst_path),
            "created_at": ref_dt.strftime("%Y-%m-%d %H:%M:%S"),
            "sync": sync_info,
        }


def sync_backup_to_external_dir(
    filename: str,
    sync_dir: str | None = None,
    keep: int | None = None,
) -> dict:
    """Alınan yedeği harici klasöre (ör. Google Drive senkron klasörü) atomik olarak kopyalar."""
    with _BACKUP_LOCK:
        return _sync_backup_locked(filename, sync_dir=sync_dir, keep=keep)


def _sync_backup_locked(
    filename: str,
    sync_dir: str | None = None,
    keep: int | None = None,
) -> dict:
    target_dir = (config.BACKUP_SYNC_DIR if sync_dir is None else sync_dir or "").strip()
    if not target_dir:
        return {"enabled": False, "synced": False, "path": None, "error": None}
    if not _BACKUP_RE.match(filename or ""):
        return {"enabled": True, "synced": False, "path": None, "error": "Geçersiz yedek dosya adı"}

    try:
        target_dir = config.validate_backup_sync_dir(target_dir)
    except ValueError as exc:
        return {"enabled": True, "synced": False, "path": None, "error": str(exc)}

    src_dir = os.path.realpath(os.path.abspath(config.BACKUP_DIR))
    src_path = os.path.realpath(os.path.abspath(os.path.join(src_dir, filename)))
    dst_dir = os.path.realpath(os.path.abspath(target_dir))
    if not os.path.isfile(src_path):
        return {"enabled": True, "synced": False, "path": None, "error": "Kaynak yedek bulunamadı"}
    if os.path.normcase(src_dir) == os.path.normcase(dst_dir):
        return {"enabled": True, "synced": True, "path": src_path, "skipped": True, "error": None}

    dst_path = os.path.join(dst_dir, filename)
    tmp_path = f"{dst_path}.{uuid.uuid4().hex[:8]}.tmp"
    try:
        os.makedirs(dst_dir, exist_ok=True)
        shutil.copy2(src_path, tmp_path)
        os.replace(tmp_path, dst_path)

        keep_limit = max(int(config.BACKUP_SYNC_KEEP if keep is None else keep), 1)
        files = sorted(
            (f for f in os.listdir(dst_dir) if _BACKUP_RE.match(f)),
            key=_backup_sort_key,
        )
        if len(files) > keep_limit:
            for old in files[:len(files) - keep_limit]:
                try:
                    os.remove(os.path.join(dst_dir, old))
                except OSError:
                    pass
        return {"enabled": True, "synced": True, "path": dst_path, "error": None}
    except OSError:
        logger.exception("Harici yedek klasörüne kopyalama başarısız: %s", dst_dir)
        try:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
        except OSError:
            pass
        return {"enabled": True, "synced": False, "path": dst_path, "error": "Harici klasöre yazılamadı"}


def detect_google_drive_dirs() -> list[dict]:
    """Bilgisayardaki olası Google Drive Masaüstü klasörlerini otomatik tespit eder."""
    candidates: list[str] = []
    drive_subfolders = ("Drive'ım", "My Drive", "Google Drive")
    for letter in string.ascii_uppercase:
        root = f"{letter}:\\"
        if not os.path.isdir(root):
            continue
        for sub in drive_subfolders:
            p = os.path.join(root, sub)
            if os.path.isdir(p):
                candidates.append(p)

    user_home = os.path.expanduser("~")
    if user_home and os.path.isdir(user_home):
        for sub in ("Google Drive", "Drive'ım", "Google Drive'ım", "My Drive"):
            p = os.path.join(user_home, sub)
            if os.path.isdir(p):
                candidates.append(p)

    seen: set[str] = set()
    results: list[dict] = []
    for path in candidates:
        norm = os.path.normcase(os.path.abspath(path))
        if norm in seen:
            continue
        seen.add(norm)
        results.append({
            "root": path,
            "suggested": os.path.join(path, "SayimYedekleri"),
        })
    return results


def list_backups() -> list[dict]:
    if not os.path.isdir(config.BACKUP_DIR):
        return []
    files = sorted(
        (f for f in os.listdir(config.BACKUP_DIR) if _BACKUP_RE.match(f)),
        key=_backup_sort_key,
        reverse=True,
    )
    out = []
    for f in files:
        p = os.path.join(config.BACKUP_DIR, f)
        try:
            st = os.stat(p)
        except OSError:
            continue
        out.append({
            "filename": f,
            "size": st.st_size,
            "created_at": datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M:%S"),
        })
    return out


def _resolve_safe_backup_file(filename: str) -> str:
    if not _BACKUP_RE.match(filename or ""):
        raise ValueError("Geçersiz yedek dosya adı")
    backup_dir = os.path.realpath(os.path.abspath(config.BACKUP_DIR))
    raw_target = os.path.join(backup_dir, filename)
    if os.path.islink(raw_target):
        raise ValueError("Geçersiz yedek dosyası")
    target_path = os.path.realpath(os.path.abspath(raw_target))
    if os.path.commonpath([backup_dir, target_path]) != backup_dir or not os.path.isfile(target_path):
        raise FileNotFoundError("Yedek bulunamadı")
    return target_path


def restore_backup(
    filename: str,
    *,
    preserve_token: tuple[str, int, str] | None = None,
) -> dict:
    src_path = _resolve_safe_backup_file(filename)

    required_tables = {"users", "count_sessions", "count_items", "products"}
    try:
        chk = sqlite3.connect(src_path)
        try:
            qc = chk.execute("PRAGMA quick_check").fetchone()
            if not qc or qc[0] != "ok":
                raise ValueError("Yedek dosyası bozuk")
            tables = {
                r[0]
                for r in chk.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()
            }
            if not required_tables.issubset(tables):
                raise ValueError("Yedek dosyası geçerli bir Sayım veritabanı değil")
        finally:
            chk.close()
    except sqlite3.DatabaseError:
        raise ValueError("Yedek dosyası geçerli bir SQLite veritabanı değil")

    safety = create_backup()

    src = sqlite3.connect(src_path)
    try:
        dst = connect()
        try:
            src.backup(dst)
        finally:
            dst.close()
    finally:
        src.close()

    with get_conn() as conn:
        conn.execute("PRAGMA journal_mode = WAL")
        _migrate(conn)
        conn.executescript(SCHEMA)
        conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        conn.execute("DELETE FROM tokens")
        if preserve_token is not None:
            token_hash, user_id, expires_at = preserve_token
            row = conn.execute(
                "SELECT id FROM users WHERE id = ? AND active = 1 AND role = 'admin'",
                (user_id,),
            ).fetchone()
            if row is not None:
                conn.execute(
                    "INSERT INTO tokens(token, user_id, expires_at) VALUES (?, ?, ?)",
                    (token_hash, user_id, expires_at),
                )

    return {"restored": filename, "safety_backup": safety["filename"]}


def delete_backup(filename: str) -> dict:
    target_path = _resolve_safe_backup_file(filename)
    os.remove(target_path)
    return {"deleted": filename}


def check_integrity(filename: str | None = None) -> dict:
    if filename is None:
        target_path = os.path.realpath(os.path.abspath(config.DB_PATH))
        target_label = os.path.basename(target_path)
    else:
        target_path = _resolve_safe_backup_file(filename)
        target_label = filename

    if not os.path.isfile(target_path):
        raise FileNotFoundError("Veritabanı dosyası bulunamadı")

    size = os.path.getsize(target_path)
    ro_uri = Path(target_path).as_uri() + "?mode=ro"
    chk = sqlite3.connect(ro_uri, uri=True, timeout=15)
    try:
        rows = [r[0] for r in chk.execute("PRAGMA integrity_check(20)").fetchall()]
        is_ok = rows == ["ok"]
        journal = chk.execute("PRAGMA journal_mode").fetchone()
        existing_tables = {
            r[0] for r in chk.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        counts = {}
        for tbl in ("users", "pharmacies", "products", "count_sessions", "count_items"):
            if tbl in existing_tables:
                counts[tbl] = chk.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()[0]
    finally:
        chk.close()

    return {
        "target": target_label,
        "ok": is_ok,
        "status": "ok" if is_ok else "; ".join(rows[:5]),
        "details": rows,
        "journal_mode": journal[0] if journal else "",
        "size": size,
        "counts": counts,
        "checked_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }


def export_clean_catalog_db(src_db_path: str, dst_db_path: str) -> None:
    """Kullanıcı/oturum/eczane verisi olmadan yalnızca ürün kataloğunu içeren temiz veritabanı üretir."""
    src_real = os.path.realpath(os.path.abspath(src_db_path))
    if not os.path.isfile(src_real):
        raise FileNotFoundError("Kaynak veritabanı bulunamadı")
    dst_real = os.path.realpath(os.path.abspath(dst_db_path))
    os.makedirs(os.path.dirname(dst_real), exist_ok=True)
    if os.path.exists(dst_real):
        os.remove(dst_real)

    src = sqlite3.connect(Path(src_real).as_uri() + "?mode=ro", uri=True, timeout=15)
    try:
        products = src.execute(
            "SELECT key, name, kind, grp, company, price, price_updated_at, reg_type, cold_chain, created_at "
            "FROM products"
        ).fetchall()
        barcodes = src.execute("SELECT barcode, key FROM product_barcodes").fetchall()
    finally:
        src.close()

    dst = sqlite3.connect(dst_real, timeout=15)
    try:
        dst.executescript(SCHEMA)
        dst.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        if products:
            dst.executemany(
                "INSERT INTO products(key, name, kind, grp, company, price, price_updated_at, "
                "reg_type, cold_chain, created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                products,
            )
        if barcodes:
            dst.executemany("INSERT INTO product_barcodes(barcode, key) VALUES (?,?)", barcodes)
        dst.commit()
    finally:
        dst.close()


if __name__ == "__main__":
    init_db()
    print("Veritabanı hazır:", config.DB_PATH)
