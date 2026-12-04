import configparser
import math
import os
import threading

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
_INI = os.path.join(BASE_DIR, "sayim_config.ini")
CONFIG_FILE = _INI
_LOCK = threading.Lock()

_cfg = configparser.ConfigParser(interpolation=None)
_cfg.read(_INI, encoding="utf-8")


def _get(key, default, cast=str, section="sayim"):
    try:
        raw = _cfg.get(section, key)
    except (configparser.NoSectionError, configparser.NoOptionError):
        raw = None
    if raw is None:                                   # ayar yok: varsayılanı kullan
        if cast is list and isinstance(default, str):
            return [x.strip() for x in default.split(",") if x.strip()]
        return default
    if cast is bool:
        return raw.strip().lower() in ("1", "true", "evet", "yes")
    if cast is list:
        return [x.strip() for x in raw.split(",") if x.strip()]
    return cast(raw)

DEBUG_ERRORS = _get("debug_errors", False, bool)  # canlıda False tutulmalıdır


# --- Sunucu ---
HOST = _get("host", "0.0.0.0")
PORT = _get("port", 5000, int)
WAITRESS_THREADS = _get("waitress_threads", 48, int)
SSE_MAX_SUBSCRIBERS = _get("sse_max_subscribers", 8, int)
SSE_TOKEN_RECHECK_SEC = 30.0
DB_PATH = _get("db_path", os.path.join(BASE_DIR, "sayim.db"))
SECRET_KEY = _get("secret_key", "degistir-beni")
HTTPS_ENABLED = _get("https_enabled", False, bool)
SSL_CERT_FILE = _get("ssl_cert_file", os.path.join(BASE_DIR, "certs", "sayim_cert.pem"))
SSL_KEY_FILE = _get("ssl_key_file", os.path.join(BASE_DIR, "certs", "sayim_key.pem"))

# --- Güvenlik ---
TOKEN_TTL_HOURS = _get("token_ttl_hours", 12, int)
SESSION_COOKIE_NAME = "sayim_session"
CSRF_COOKIE_NAME = "sayim_csrf"
CSRF_HEADER_NAME = "X-CSRF-Token"
MAX_FAILED_LOGINS = _get("max_failed_logins", 5, int)
LOCK_MINUTES = _get("lock_minutes", 10, int)
LOGIN_RATE_LIMIT_MAX = _get("login_rate_limit_max", 15, int)
LOGIN_RATE_LIMIT_WINDOW_SEC = _get("login_rate_limit_window_sec", 300, int)

# --- Sayım kuralları ---
# reject: aynı seri tekrar okutulamaz | warn: uyarı verip kaydeder
ALLOW_ANY_BARCODE = _get("allow_any_barcode", True, bool)   # iç barkodlar (Code128 vb.)
ENFORCE_CHECK_DIGIT = _get("enforce_check_digit", False, bool)
SERIAL_LEN_HINTS = [int(x) for x in _get("serial_len_hints", "", list)]  # GS yoksa tahmin için

# --- Rapor eşikleri ---
DIFF_TOLERANCE_PCT = _get("diff_tolerance_pct", 0.0, float)
DIFF_TOLERANCE_QTY = _get("diff_tolerance_qty", 0, int)
EXPIRY_WARN_DAYS = _get("expiry_warn_days", 90, int)

# --- Yedekleme ---
BACKUP_DIR = _get("backup_dir", os.path.join(BASE_DIR, "backups"))
LOG_DIR = _get("log_dir", os.path.join(BASE_DIR, "logs"))
BACKUP_KEEP = _get("backup_keep", 14, int)
AUTO_BACKUP_HOURS = _get("auto_backup_hours", 0, int)
AUTO_BACKUP_MODE = _get("auto_backup_mode", "interval")  # interval | even_hours | odd_hours
BACKUP_SYNC_DIR = _get("backup_sync_dir", "")
BACKUP_SYNC_KEEP = _get("backup_sync_keep", 14, int)

# --- Kalite & Anomali Denetimi ---
ANOMALY_HIGH_QTY = _get("anomaly_high_qty", 50, int)

# Bazı okuyucuların GS (ASCII 29) yerine gönderdiği karakterler
GS_ALIASES = _get("gs_aliases", "<GS>,{GS},^],\u241d", list)

MIN_PASSWORD_LEN = _get("min_password_len", 6, int)

# --- Excel içe aktarma ---
UPLOAD_DIR = _get("upload_dir", os.path.join(BASE_DIR, "uploads"))
MAX_UPLOAD_MB = _get("max_upload_mb", 20, int)
UPLOAD_KEEP_HOURS = _get("upload_keep_hours", 24, int)
PREVIEW_ROWS = _get("preview_rows", 10, int)
ERROR_REPORT_LIMIT = _get("error_report_limit", 200, int)
# Stok dosyasında aynı barkod birden fazla satırdaysa: topla | son | hata
STOCK_DUP_POLICY = _get("stock_dup_policy", "topla")
EMPTY_QTY_AS_ZERO = _get("empty_qty_as_zero", True, bool)

# --- Sayım ekranı ---
MAX_QTY_PER_SCAN = _get("max_qty_per_scan", 999, int)
EXPIRED_POLICY = _get("expired_policy", "uyar")                 # uyar | reddet
REQUIRE_DATAMATRIX_FOR_DRUGS = _get("require_datamatrix_for_drugs", True, bool)
SHOW_STOCK_TO_COUNTER = _get("show_stock_to_counter", False, bool)
AUTO_INTERNET_LOOKUP = _get("auto_internet_lookup", True, bool)
UNDO_WINDOW_MINUTES = _get("undo_window_minutes", 30, int)
MAX_BATCH_SIZE = _get("max_batch_size", 500, int)

# --- Rapor ---
REPORT_DEFAULT_LIMIT = _get("report_default_limit", 100, int)
REPORT_MAX_LIMIT = _get("report_max_limit", 1000, int)
EXPORT_DETAIL_SHEET = _get("export_detail_sheet", True, bool)

# --- Canlı Düzenlenebilir Ayarlar ---
EDITABLE_SETTINGS = {
    "show_stock_to_counter": ("SHOW_STOCK_TO_COUNTER", "bool", None),
    "require_datamatrix_for_drugs": ("REQUIRE_DATAMATRIX_FOR_DRUGS", "bool", None),
    "auto_internet_lookup": ("AUTO_INTERNET_LOOKUP", "bool", None),
    "expired_policy": ("EXPIRED_POLICY", "enum", ("uyar", "reddet")),
    "expiry_warn_days": ("EXPIRY_WARN_DAYS", "int", (1, 3650)),
    "max_qty_per_scan": ("MAX_QTY_PER_SCAN", "int", (1, 100000)),
    "undo_window_minutes": ("UNDO_WINDOW_MINUTES", "int", (0, 1440)),
    "diff_tolerance_qty": ("DIFF_TOLERANCE_QTY", "int", (0, 100000)),
    "diff_tolerance_pct": ("DIFF_TOLERANCE_PCT", "float", (0.0, 100.0)),
    "stock_dup_policy": ("STOCK_DUP_POLICY", "enum", ("topla", "son", "hata")),
    "backup_keep": ("BACKUP_KEEP", "int", (1, 100)),
    "auto_backup_hours": ("AUTO_BACKUP_HOURS", "int", (0, 720)),
    "auto_backup_mode": ("AUTO_BACKUP_MODE", "enum", ("interval", "even_hours", "odd_hours")),
    "backup_sync_dir": ("BACKUP_SYNC_DIR", "str", 500),
    "backup_sync_keep": ("BACKUP_SYNC_KEEP", "int", (1, 200)),
    "anomaly_high_qty": ("ANOMALY_HIGH_QTY", "int", (2, 100000)),
    "export_detail_sheet": ("EXPORT_DETAIL_SHEET", "bool", None),
}


def validate_backup_sync_dir(raw_path: str | None) -> str:
    """Harici yedek senkron klasör yolunu UNC/ağ paylaşımı ve uygulama içi dizinlere karşı doğrular."""
    if raw_path is None:
        return ""
    val = str(raw_path).strip()
    if not val:
        return ""
    if any(ch in val for ch in ("\r", "\n", "\x00")):
        raise ValueError("Yedek klasör yolu geçersiz karakter içeriyor")
    if len(val) > 500:
        raise ValueError("Yedek klasör yolu en fazla 500 karakter olabilir")
    if val.startswith(("\\\\", "//", "\\")):
        raise ValueError("Ağ paylaşımı (UNC) yolları yedek hedefi olarak kullanılamaz")
    if not os.path.isabs(val):
        raise ValueError("Yedek senkron klasörü mutlak (tam) bir yerel yol olmalıdır")
    real_target = os.path.realpath(os.path.abspath(val))
    real_base = os.path.realpath(os.path.abspath(BASE_DIR))
    try:
        if os.path.commonpath([real_base, real_target]) == real_base:
            raise ValueError("Uygulama dizini içindeki klasörler harici yedek hedefi olarak kullanılamaz")
    except ValueError as exc:
        if "Uygulama dizini" in str(exc):
            raise
    return val


def get_editable_settings() -> dict:
    return {key: globals()[attr] for key, (attr, _, _) in EDITABLE_SETTINGS.items()}


def _coerce_setting(key, raw):
    _, kind, extra = EDITABLE_SETTINGS[key]
    if kind == "bool":
        if isinstance(raw, bool):
            return raw
        if isinstance(raw, str):
            low = raw.strip().lower()
            if low in ("1", "true", "evet", "yes"):
                return True
            if low in ("0", "false", "hayir", "hayır", "no"):
                return False
        raise ValueError(f"'{key}' için geçersiz mantıksal değer")

    if kind == "enum":
        if raw is None or isinstance(raw, (bool, list, dict)):
            raise ValueError(f"'{key}' için geçersiz seçim")
        val = str(raw).strip()
        if val not in extra:
            raise ValueError(f"'{key}' değeri {', '.join(extra)} olmalıdır")
        return val

    if kind == "int":
        if isinstance(raw, bool) or raw is None or isinstance(raw, (list, dict)):
            raise ValueError(f"'{key}' tam sayı olmalıdır")
        if isinstance(raw, float) and not raw.is_integer():
            raise ValueError(f"'{key}' tam sayı olmalıdır")
        try:
            val = int(raw)
        except (TypeError, ValueError):
            raise ValueError(f"'{key}' tam sayı olmalıdır")
        lo, hi = extra
        if val < lo or val > hi:
            raise ValueError(f"'{key}' {lo} ile {hi} arasında olmalıdır")
        return val

    if kind == "float":
        if isinstance(raw, bool) or raw is None or isinstance(raw, (list, dict)):
            raise ValueError(f"'{key}' sayı olmalıdır")
        s = str(raw).strip().replace(",", ".") if isinstance(raw, str) else raw
        try:
            val = float(s)
        except (TypeError, ValueError):
            raise ValueError(f"'{key}' sayı olmalıdır")
        if math.isnan(val) or math.isinf(val):
            raise ValueError(f"'{key}' geçersiz sayı")
        lo, hi = extra
        if val < lo or val > hi:
            raise ValueError(f"'{key}' {lo} ile {hi} arasında olmalıdır")
        return round(val, 4)

    if kind == "str":
        if raw is None:
            return ""
        if isinstance(raw, (bool, list, dict)):
            raise ValueError(f"'{key}' metin olmalıdır")
        if key == "backup_sync_dir":
            return validate_backup_sync_dir(raw)
        val = str(raw).strip()
        if any(ch in val for ch in ("\r", "\n", "\x00")):
            raise ValueError(f"'{key}' geçersiz karakter içeriyor")
        max_len = int(extra) if extra else 500
        if len(val) > max_len:
            raise ValueError(f"'{key}' en fazla {max_len} karakter olabilir")
        return val

    raise ValueError(f"Desteklenmeyen ayar türü: {key}")


def update_settings(updates: dict) -> dict:
    if not isinstance(updates, dict) or not updates:
        raise ValueError("Güncellenecek ayar belirtilmedi")

    validated = {}
    for key, raw in updates.items():
        if key not in EDITABLE_SETTINGS:
            raise ValueError(f"Düzenlenemez veya bilinmeyen ayar: {key}")
        validated[key] = _coerce_setting(key, raw)

    with _LOCK:
        cfg = configparser.ConfigParser(interpolation=None)
        if os.path.isfile(CONFIG_FILE):
            cfg.read(CONFIG_FILE, encoding="utf-8")
        if not cfg.has_section("sayim"):
            cfg.add_section("sayim")
        for key, val in validated.items():
            _, kind, _ = EDITABLE_SETTINGS[key]
            ini_val = ("true" if val else "false") if kind == "bool" else str(val)
            cfg.set("sayim", key, ini_val)

        os.makedirs(os.path.dirname(os.path.abspath(CONFIG_FILE)), exist_ok=True)
        tmp_path = CONFIG_FILE + ".tmp"
        with open(tmp_path, "w", encoding="utf-8") as f:
            cfg.write(f)
        os.replace(tmp_path, CONFIG_FILE)

        for key, val in validated.items():
            attr, _, _ = EDITABLE_SETTINGS[key]
            globals()[attr] = val

    return get_editable_settings()
