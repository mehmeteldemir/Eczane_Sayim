"""Sistem yönetimi, yedekleme, bütünlük kontrolü, ayarlar ve ağ bilgisi servisi."""
import base64
import io
import logging
import os
import re
import socket
import threading
import time
import uuid
from datetime import datetime, timedelta

import qrcode
import qrcode.image.svg

import certs
import config
import db
import events
import maintenance
import security
import server
from core_time import FMT, now_str
from repositories.audit_repository import AuditRepository
from repositories.user_repository import UserRepository
from services.errors import (
    ConflictError,
    NotFoundError,
    ServiceError,
    ServiceUnavailableError,
    ValidationError,
)

logger = logging.getLogger("sayim")
BACKUP_NAME_RE = re.compile(r"^sayim_\d{8}_\d{6}(?:_\d{1,3})?\.db$")

_scheduler_lock = threading.Lock()
_scheduler_thread: threading.Thread | None = None
_scheduler_stop_event: threading.Event | None = None

_lan_ips_lock = threading.Lock()
_lan_ips_cache: tuple[float, list[str]] | None = None
_LAN_IPS_TTL_SEC = 60.0

_drive_dirs_lock = threading.Lock()
_drive_dirs_cache: tuple[float, list[dict]] | None = None
_DRIVE_DIRS_TTL_SEC = 120.0


def build_qr_svg_data_uri(payload: str) -> str:
    """Verilen metin için beyaz zeminli SVG QR kodunu data URI olarak üretir."""
    qr = qrcode.QRCode(
        version=None,
        error_correction=qrcode.constants.ERROR_CORRECT_M,
        box_size=10,
        border=2,
    )
    qr.add_data(payload)
    qr.make(fit=True)
    buf = io.BytesIO()
    qr.make_image(image_factory=qrcode.image.svg.SvgPathImage).save(buf)
    svg_text = buf.getvalue().decode("utf-8")
    svg_with_bg = svg_text.replace(
        "<path ",
        '<rect width="100%" height="100%" fill="#ffffff"/><path ',
        1,
    )
    encoded = base64.b64encode(svg_with_bg.encode("utf-8")).decode("ascii")
    return f"data:image/svg+xml;base64,{encoded}"


def get_lan_ips(*, use_cache: bool = True) -> list[str]:
    """Yerel ağ (LAN) IPv4 adreslerini tespit eder (isteğe bağlı 60 sn önbellekli)."""
    global _lan_ips_cache
    now_mono = time.monotonic()
    if use_cache:
        with _lan_ips_lock:
            if _lan_ips_cache is not None and (now_mono - _lan_ips_cache[0]) < _LAN_IPS_TTL_SEC:
                return list(_lan_ips_cache[1])

    ips = []
    for target in (("8.8.8.8", 80), ("10.255.255.255", 1)):
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                s.connect(target)
                ip = s.getsockname()[0]
                if ip and not ip.startswith(("127.", "169.254.")) and ip not in ips:
                    ips.append(ip)
            finally:
                s.close()
        except OSError:
            pass
    try:
        for ip in socket.gethostbyname_ex(socket.gethostname())[2]:
            if ip and not ip.startswith(("127.", "169.254.")) and ip not in ips:
                ips.append(ip)
    except OSError:
        pass
    with _lan_ips_lock:
        _lan_ips_cache = (time.monotonic(), list(ips))
    return ips


def _cached_drive_dirs() -> list[dict]:
    global _drive_dirs_cache
    now_mono = time.monotonic()
    with _drive_dirs_lock:
        if _drive_dirs_cache is not None and (now_mono - _drive_dirs_cache[0]) < _DRIVE_DIRS_TTL_SEC:
            return list(_drive_dirs_cache[1])
    dirs = db.detect_google_drive_dirs()
    with _drive_dirs_lock:
        _drive_dirs_cache = (time.monotonic(), list(dirs))
    return dirs


def next_scheduled_backup_at(now_dt: datetime | None = None) -> str | None:
    """Etkin yedekleme zamanlamasına göre bir sonraki planlı yedek saatini döner."""
    mode = (config.AUTO_BACKUP_MODE or "interval").strip()
    ref_now = now_dt or datetime.now()
    if mode in ("even_hours", "odd_hours"):
        parity = 0 if mode == "even_hours" else 1
        if ref_now.hour % 2 == parity:
            slot_start = ref_now.replace(minute=0, second=0, microsecond=0)
            slot_end = slot_start + timedelta(hours=1)
            if not _has_backup_in_slot(db.list_backups(), slot_start, slot_end):
                return ref_now.strftime(FMT)
        candidate = ref_now.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
        while candidate.hour % 2 != parity:
            candidate += timedelta(hours=1)
        return candidate.strftime(FMT)

    hours = int(config.AUTO_BACKUP_HOURS or 0)
    if hours <= 0:
        return None
    existing = db.list_backups()
    if existing:
        try:
            latest_dt = datetime.strptime(existing[0]["created_at"], FMT)
            target = latest_dt + timedelta(hours=hours)
            return max(target, ref_now).strftime(FMT)
        except ValueError:
            pass
    return ref_now.strftime(FMT)


def _has_backup_in_slot(existing: list[dict], slot_start: datetime, slot_end: datetime) -> bool:
    for item in existing:
        try:
            created_dt = datetime.strptime(item["created_at"], FMT)
        except (KeyError, ValueError):
            continue
        if slot_start <= created_dt < slot_end:
            return True
    return False


def run_scheduled_backup_if_due(now_dt: datetime | None = None) -> dict | None:
    """Otomatik yedekleme zamanı geldiyse yeni yedek alır, harici klasöre kopyalar ve doğrular."""
    mode = (config.AUTO_BACKUP_MODE or "interval").strip()
    ref_now = now_dt or datetime.now()
    existing = db.list_backups()

    if mode in ("even_hours", "odd_hours"):
        parity = 0 if mode == "even_hours" else 1
        if ref_now.hour % 2 != parity:
            return None
        slot_start = ref_now.replace(minute=0, second=0, microsecond=0)
        slot_end = slot_start + timedelta(hours=1)
        if _has_backup_in_slot(existing, slot_start, slot_end):
            return None
    else:
        hours = int(config.AUTO_BACKUP_HOURS or 0)
        if hours <= 0:
            return None
        if existing:
            try:
                latest_dt = datetime.strptime(existing[0]["created_at"], FMT)
                age_sec = (ref_now - latest_dt).total_seconds()
                if age_sec < hours * 3600:
                    return None
            except ValueError:
                pass

    info = db.create_backup(now_dt=now_dt)
    chk = db.check_integrity(info["filename"])
    sync = info.get("sync") or {}
    sync_note = ""
    if sync.get("enabled"):
        if sync.get("synced"):
            sync_note = ", drive=ok"
        else:
            sync_note = f", drive=hata({sync.get('error')})"
            logger.warning("Harici/Drive yedek kopyalama başarısız: %s", sync.get("error"))
    with db.get_conn() as conn:
        AuditRepository(conn).record(
            None,
            "zamanlanmis_yedek",
            f"{info['filename']} (mod={mode}, butunluk={'ok' if chk['ok'] else 'hata'}{sync_note})",
        )
    return {**info, "integrity_ok": chk["ok"]}


def start_backup_scheduler() -> None:
    """Arka planda periyodik yedekleme iş parçacığını bir kez başlatır."""
    global _scheduler_thread, _scheduler_stop_event
    with _scheduler_lock:
        if _scheduler_thread is not None and _scheduler_thread.is_alive():
            return
        stop_evt = threading.Event()
        _scheduler_stop_event = stop_evt

        def _loop():
            while not stop_evt.wait(timeout=30.0):
                if not maintenance.try_enter_request():
                    continue
                try:
                    result = run_scheduled_backup_if_due()
                    if result:
                        logger.info(
                            "Zamanlanmış yedek alındı: %s (bütünlük=%s)",
                            result["filename"],
                            result["integrity_ok"],
                        )
                except Exception:
                    logger.exception("Zamanlanmış yedekleme başarısız")
                finally:
                    maintenance.exit_request()

        t = threading.Thread(target=_loop, name="sayim-auto-backup", daemon=True)
        _scheduler_thread = t
        t.start()


def stop_backup_scheduler() -> None:
    """Arka plandaki zamanlanmış yedekleme iş parçacığını durdurur ve sonlanmasını bekler."""
    global _scheduler_thread, _scheduler_stop_event
    with _scheduler_lock:
        stop_evt = _scheduler_stop_event
        thread = _scheduler_thread
        _scheduler_stop_event = None
        _scheduler_thread = None
    if stop_evt is not None:
        stop_evt.set()
    if thread is not None and thread.is_alive():
        thread.join(timeout=2.0)


class SystemService:
    """Sağlık, denetim kaydı, ayarlar ve yedekleme işlemlerini yürütür."""

    def __init__(self, conn_factory=None, user_repo_cls=UserRepository, audit_cls=AuditRepository):
        self._conn_factory = conn_factory
        self._user_repo_cls = user_repo_cls
        self._audit_cls = audit_cls

    def _conn(self):
        return self._conn_factory() if self._conn_factory is not None else db.get_conn()

    def check_health(self, started_monotonic: float) -> dict:
        """Veritabanı bağlantısını sınar ve sunucu çalışma süresini döner."""
        try:
            with self._conn() as conn:
                self._user_repo_cls(conn).ping()
        except Exception:
            raise ServiceUnavailableError("Veritabanı erişilemiyor")
        ts = now_str()
        return {
            "status": "ok",
            "db": "ok",
            "uptime_sec": int(time.monotonic() - started_monotonic),
            "server_time": ts,
            "time": ts,
        }

    def list_audit(self, q: str, action: str, limit: int) -> list[dict]:
        """Denetim kayıtlarını listeler."""
        with self._conn() as conn:
            rows = self._user_repo_cls(conn).list_audit_logs(q, action, limit)
        return [dict(r) for r in rows]

    def get_public_config(self) -> dict:
        """İstemci arayüzünün ihtiyaç duyduğu salt-okunur ayarları döner."""
        return {
            "show_stock_to_counter": config.SHOW_STOCK_TO_COUNTER,
            "max_qty_per_scan": config.MAX_QTY_PER_SCAN,
            "undo_window_minutes": config.UNDO_WINDOW_MINUTES,
            "expiry_warn_days": config.EXPIRY_WARN_DAYS,
            "expired_policy": config.EXPIRED_POLICY,
            "require_datamatrix_for_drugs": config.REQUIRE_DATAMATRIX_FOR_DRUGS,
            "auto_internet_lookup": config.AUTO_INTERNET_LOOKUP,
            "diff_tolerance_qty": config.DIFF_TOLERANCE_QTY,
            "diff_tolerance_pct": config.DIFF_TOLERANCE_PCT,
            "anomaly_high_qty": config.ANOMALY_HIGH_QTY,
            "auto_backup_hours": config.AUTO_BACKUP_HOURS,
            "auto_backup_mode": config.AUTO_BACKUP_MODE,
            "max_upload_mb": config.MAX_UPLOAD_MB,
        }

    def get_mobile_connect_info(self, selected_ip: str | None = None) -> dict:
        """Aynı yerel ağdaki mobil cihazların bağlanacağı adres ve QR kodunu döner."""
        lan_ips = get_lan_ips()
        lan_available = bool(lan_ips)
        candidates = lan_ips if lan_available else ["127.0.0.1"]
        chosen = selected_ip.strip() if selected_ip else ""
        if chosen not in candidates:
            chosen = candidates[0]
        primary_url = server.build_url(chosen)
        ca_cert_url = f"{primary_url}/sertifika.crt" if config.HTTPS_ENABLED else None
        return {
            "primary_ip": chosen,
            "primary_url": primary_url,
            "urls": [{"ip": ip, "url": server.build_url(ip)} for ip in candidates],
            "https_enabled": bool(config.HTTPS_ENABLED),
            "port": int(config.PORT),
            "lan_available": lan_available,
            "qr_data_uri": build_qr_svg_data_uri(primary_url),
            "ca_cert_url": ca_cert_url,
        }

    def resolve_ca_cert_path(self) -> str:
        """İstemcilere dağıtılacak genel kök CA sertifikasını salt-okunur olarak döner."""
        if not config.HTTPS_ENABLED:
            raise NotFoundError("HTTPS etkin değil")
        ca_path = certs.ca_cert_path_for(config.SSL_CERT_FILE)
        if not os.path.isfile(ca_path):
            raise NotFoundError("Kök sertifika henüz oluşturulmamış")
        return ca_path

    def list_backups(self) -> list[dict]:
        """Mevcut yedek dosyalarını listeler."""
        return db.list_backups()

    def create_backup(self, user_id: int) -> dict:
        """Yeni veritabanı yedeği alır, harici klasöre kopyalar ve denetim kaydına işler."""
        info = db.create_backup()
        sync = info.get("sync") or {}
        detail = info["filename"]
        if sync.get("enabled"):
            detail += " (drive=ok)" if sync.get("synced") else f" (drive=hata:{sync.get('error')})"
        with self._conn() as conn:
            self._audit_cls(conn).record(user_id, "yedek_alindi", detail[:240])
        return info

    def get_backup_sync_status(self) -> dict:
        """Harici/Google Drive yedekleme klasörünün durumunu ve zamanlama özetini döner."""
        sync_dir = (config.BACKUP_SYNC_DIR or "").strip()
        dir_exists = bool(sync_dir and os.path.isdir(sync_dir))
        dir_writable = False
        synced_count = 0
        latest_synced = None
        error = None

        if sync_dir:
            if dir_exists:
                try:
                    files = sorted(
                        (f for f in os.listdir(sync_dir) if BACKUP_NAME_RE.match(f)),
                        key=db.backup_sort_key,
                        reverse=True,
                    )
                    synced_count = len(files)
                    if files:
                        latest_path = os.path.join(sync_dir, files[0])
                        st = os.stat(latest_path)
                        latest_synced = {
                            "filename": files[0],
                            "size": st.st_size,
                            "created_at": datetime.fromtimestamp(st.st_mtime).strftime(FMT),
                        }
                    dir_writable = os.access(sync_dir, os.W_OK)
                except OSError:
                    logger.warning("Harici yedek klasörü okunamadı/yazılamadı: %s", sync_dir, exc_info=True)
                    error = "Harici yedek klasörüne erişilemiyor"
            else:
                error = "Klasör henüz mevcut değil (ilk yedekte oluşturulacak veya test edilebilir)"

        return {
            "auto_backup_mode": config.AUTO_BACKUP_MODE,
            "auto_backup_hours": int(config.AUTO_BACKUP_HOURS or 0),
            "next_scheduled_at": next_scheduled_backup_at(),
            "backup_sync_dir": sync_dir,
            "backup_sync_keep": int(config.BACKUP_SYNC_KEEP or 14),
            "enabled": bool(sync_dir),
            "dir_exists": dir_exists,
            "dir_writable": dir_writable,
            "synced_count": synced_count,
            "latest_synced": latest_synced,
            "error": error,
            "detected_drive_dirs": _cached_drive_dirs(),
        }

    def test_backup_sync_dir(self, path_override: str | None = None) -> dict:
        """Belirtilen Google Drive / harici yedek klasörünün yazılabilirliğini test eder."""
        raw = config.BACKUP_SYNC_DIR if path_override is None else path_override
        raw_str = str(raw or "").strip()
        if not raw_str:
            raise ValidationError("Lütfen önce bir Google Drive / harici yedek klasör yolu girin")
        try:
            target = config.validate_backup_sync_dir(raw_str)
        except ValueError as exc:
            raise ValidationError(str(exc))

        abs_target = os.path.realpath(os.path.abspath(target))
        drive, _ = os.path.splitdrive(abs_target)
        if drive and not os.path.isdir(drive + os.sep):
            raise ValidationError("Belirtilen sürücü veya kök dizin bulunamadı")
        probe = os.path.join(abs_target, f".sayim_sync_test_{uuid.uuid4().hex[:8]}.tmp")
        try:
            os.makedirs(abs_target, exist_ok=True)
            with open(probe, "wb") as handle:
                handle.write(b"sayim-backup-sync-test")
            os.remove(probe)
        except OSError:
            logger.warning("Harici yedek klasörü testi başarısız: %s", abs_target, exc_info=True)
            raise ValidationError("Klasöre yazılamadı; izinleri ve yolu kontrol edin")

        return {
            "path": abs_target,
            "writable": True,
            "message": "Klasör erişilebilir ve yedek yazmaya hazır",
        }

    def resolve_backup_path(self, filename: str) -> str:
        """İndirilecek yedek dosyasının güvenli tam yolunu döner."""
        if not BACKUP_NAME_RE.match(filename or ""):
            raise ValidationError("Geçersiz yedek dosya adı")
        backup_dir = os.path.realpath(os.path.abspath(config.BACKUP_DIR))
        raw_path = os.path.join(backup_dir, filename)
        if os.path.islink(raw_path):
            raise ValidationError("Geçersiz yedek dosyası")
        path = os.path.realpath(os.path.abspath(raw_path))
        if os.path.commonpath([backup_dir, path]) != backup_dir or not os.path.isfile(path):
            raise NotFoundError("Yedek bulunamadı")
        return path

    def restore_backup(
        self,
        filename: str,
        user_id: int,
        username: str,
        *,
        current_token: str | None = None,
        expires_at: str | None = None,
    ) -> dict:
        """Bakım penceresi altında aktif istekleri boşaltarak yedeği geri yükler."""
        preserve = (
            (security.hash_token(current_token), user_id, expires_at)
            if current_token and expires_at
            else None
        )
        try:
            with maintenance.maintenance_window(exclude_current_request=True):
                info = db.restore_backup(filename, preserve_token=preserve)
                events.clear_tickets()
        except RuntimeError as e:
            raise ConflictError(str(e))
        except ValueError as e:
            raise ValidationError(str(e))
        except FileNotFoundError as e:
            raise NotFoundError(str(e))
        logger.warning("Yedek geri yüklendi: %s (kullanıcı=%s)", filename, username)
        with self._conn() as conn:
            self._audit_cls(conn).record(
                user_id,
                "yedek_geri_yuklendi",
                f"{filename} (önceki: {info['safety_backup']})",
            )
        return info

    def delete_backup(self, filename: str, user_id: int) -> dict:
        """Yedek dosyasını siler."""
        try:
            info = db.delete_backup(filename)
        except ValueError as e:
            raise ValidationError(str(e))
        except FileNotFoundError as e:
            raise NotFoundError(str(e))
        with self._conn() as conn:
            self._audit_cls(conn).record(user_id, "yedek_silindi", filename)
        return info

    def check_integrity(self) -> dict:
        """Canlı veritabanının bütünlük kontrolünü çalıştırır."""
        try:
            return db.check_integrity(None)
        except Exception:
            logger.exception("Veritabanı bütünlük kontrolü başarısız")
            raise ServiceError(
                "Bütünlük kontrolü çalıştırılamadı; ayrıntılar sunucu logunda",
                status_code=500,
            )

    def verify_backup(self, filename: str) -> dict:
        """Belirtilen yedek dosyasının bütünlüğünü kontrol eder."""
        try:
            return db.check_integrity(filename)
        except ValueError as e:
            raise ValidationError(str(e))
        except FileNotFoundError as e:
            raise NotFoundError(str(e))

    def get_settings(self) -> dict:
        """Canlı düzenlenebilir ayarları döner."""
        return config.get_editable_settings()

    def update_settings(self, data: dict, user_id: int) -> dict:
        """Canlı ayarları doğrular, diske yazar ve denetim kaydına işler."""
        try:
            updated = config.update_settings(data)
        except ValueError as e:
            raise ValidationError(str(e))
        summary = ", ".join(f"{k}={updated[k]}" for k in sorted(data) if k in updated)
        with self._conn() as conn:
            self._audit_cls(conn).record(user_id, "ayarlar_guncellendi", summary[:240])
        return updated
