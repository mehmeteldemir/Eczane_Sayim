import os
import re
import secrets
import shutil
import sqlite3
import string
from contextlib import contextmanager
from datetime import datetime

from werkzeug.security import generate_password_hash

import config

_BACKUP_RE = re.compile(r"^sayim_\d{8}_\d{6}(?:_\d{1,3})?\.db$")


def _backup_sort_key(name: str):
    return (name[:21], int(name[22:-3]) if len(name) > 24 else 0)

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
"""


def connect():
    conn = sqlite3.connect(config.DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA synchronous = NORMAL")
    conn.execute("PRAGMA busy_timeout = 30000")
    conn.execute("PRAGMA temp_store = MEMORY")
    conn.execute("PRAGMA cache_size = -16000")
    return conn


@contextmanager
def get_conn():
    conn = connect()
    try:
        yield conn
        conn.commit()
    except Exception:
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


SCHEMA_VERSION = 2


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
    tmp_path = dst_path + ".tmp"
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
        key=_backup_sort_key,
    )
    if len(files) > keep:
        for old in files[:len(files) - keep]:
            try:
                os.remove(os.path.join(config.BACKUP_DIR, old))
            except OSError:
                pass

    sync_info = sync_backup_to_external_dir(fname)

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
    target_dir = (config.BACKUP_SYNC_DIR if sync_dir is None else sync_dir or "").strip()
    if not target_dir:
        return {"enabled": False, "synced": False, "path": None, "error": None}
    if not _BACKUP_RE.match(filename or ""):
        return {"enabled": True, "synced": False, "path": None, "error": "Geçersiz yedek dosya adı"}

    src_dir = os.path.abspath(config.BACKUP_DIR)
    src_path = os.path.abspath(os.path.join(src_dir, filename))
    dst_dir = os.path.abspath(target_dir)
    if not os.path.isfile(src_path):
        return {"enabled": True, "synced": False, "path": None, "error": "Kaynak yedek bulunamadı"}
    if os.path.normcase(src_dir) == os.path.normcase(dst_dir):
        return {"enabled": True, "synced": True, "path": src_path, "skipped": True, "error": None}

    dst_path = os.path.join(dst_dir, filename)
    tmp_path = dst_path + ".tmp"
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
    except OSError as exc:
        try:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
        except OSError:
            pass
        return {"enabled": True, "synced": False, "path": dst_path, "error": str(exc)}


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


def restore_backup(
    filename: str,
    *,
    preserve_token: tuple[str, int, str] | None = None,
) -> dict:
    if not _BACKUP_RE.match(filename or ""):
        raise ValueError("Geçersiz yedek dosya adı")
    backup_dir = os.path.abspath(config.BACKUP_DIR)
    src_path = os.path.abspath(os.path.join(backup_dir, filename))
    if os.path.commonpath([backup_dir, src_path]) != backup_dir or not os.path.isfile(src_path):
        raise FileNotFoundError("Yedek bulunamadı")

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
    if not _BACKUP_RE.match(filename or ""):
        raise ValueError("Geçersiz yedek dosya adı")
    backup_dir = os.path.abspath(config.BACKUP_DIR)
    target_path = os.path.abspath(os.path.join(backup_dir, filename))
    if os.path.commonpath([backup_dir, target_path]) != backup_dir or not os.path.isfile(target_path):
        raise FileNotFoundError("Yedek bulunamadı")
    os.remove(target_path)
    return {"deleted": filename}


def check_integrity(filename: str | None = None) -> dict:
    if filename is None:
        target_path = os.path.abspath(config.DB_PATH)
        target_label = os.path.basename(target_path)
    else:
        if not _BACKUP_RE.match(filename or ""):
            raise ValueError("Geçersiz yedek dosya adı")
        backup_dir = os.path.abspath(config.BACKUP_DIR)
        target_path = os.path.abspath(os.path.join(backup_dir, filename))
        if os.path.commonpath([backup_dir, target_path]) != backup_dir or not os.path.isfile(target_path):
            raise FileNotFoundError("Yedek bulunamadı")
        target_label = filename

    if not os.path.isfile(target_path):
        raise FileNotFoundError("Veritabanı dosyası bulunamadı")

    size = os.path.getsize(target_path)
    chk = sqlite3.connect(f"file:{target_path}?mode=ro", uri=True, timeout=15)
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


if __name__ == "__main__":
    init_db()
    print("Veritabanı hazır:", config.DB_PATH)
