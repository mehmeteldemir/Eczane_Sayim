"""İTS iletişim, bildirim iletimi, GTIN ad çözümleme ve karekod mutabakatı iş kuralları."""
import csv
import hashlib
import logging
import os
import re
import threading
import time
from io import StringIO

import requests

import db
import gs1
from repositories.audit_repository import AuditRepository
from repositories.its_repository import ItsRepository
from repositories.product_repository import ProductRepository
from services.errors import ForbiddenError, GatewayError, NotFoundError, ValidationError
from services.spreadsheet import MAX_UPLOAD_ROWS, canonical_gs1, load_xlsx_bytes_readonly

logger = logging.getLogger("sayim")
_ITS_TIMEOUT = (5, 25)
_ITS_TOKEN_CACHE_TTL_SEC = 600.0
_MAX_ITS_TOKEN_CACHE = 64
_its_token_lock = threading.Lock()
_its_token_cache: dict[tuple[str, str, str], tuple[str, float]] = {}


def clear_its_token_cache() -> None:
    """Bellekteki İTS token önbelleğini temizler."""
    with _its_token_lock:
        _its_token_cache.clear()


def _its_cache_key(base_url: str, username: str, password: str) -> tuple[str, str, str]:
    pw_digest = hashlib.sha256(password.encode("utf-8")).hexdigest()
    return (base_url, username, pw_digest)


def _get_cached_its_token(base_url: str, username: str, password: str) -> str | None:
    key = _its_cache_key(base_url, username, password)
    now_mono = time.monotonic()
    with _its_token_lock:
        entry = _its_token_cache.get(key)
        if not entry:
            return None
        token, exp = entry
        if exp <= now_mono:
            _its_token_cache.pop(key, None)
            return None
        return token


def _store_cached_its_token(base_url: str, username: str, password: str, token: str) -> None:
    key = _its_cache_key(base_url, username, password)
    now_mono = time.monotonic()
    with _its_token_lock:
        expired = [k for k, (_, exp) in _its_token_cache.items() if exp <= now_mono]
        for k in expired:
            _its_token_cache.pop(k, None)
        while len(_its_token_cache) >= _MAX_ITS_TOKEN_CACHE and key not in _its_token_cache:
            oldest_key = min(_its_token_cache, key=lambda k: _its_token_cache[k][1])
            _its_token_cache.pop(oldest_key, None)
        _its_token_cache[key] = (token, now_mono + _ITS_TOKEN_CACHE_TTL_SEC)


def _invalidate_cached_its_token(base_url: str, username: str, password: str) -> None:
    key = _its_cache_key(base_url, username, password)
    with _its_token_lock:
        _its_token_cache.pop(key, None)

_ITS_HEADER_WORDS = frozenset({
    "gtin", "barkod", "karekod", "datamatrix", "seri", "serino", "seri no", "sn",
})

ITS_ENVIRONMENTS = {
    "test": ("test", "https://itstest2.saglik.gov.tr"),
    "https://itstest2.saglik.gov.tr": ("test", "https://itstest2.saglik.gov.tr"),
    "live": ("live", "https://its2.saglik.gov.tr"),
    "prod": ("live", "https://its2.saglik.gov.tr"),
    "https://its2.saglik.gov.tr": ("live", "https://its2.saglik.gov.tr"),
}

ALLOWED_ITS_ENDPOINTS = frozenset({
    "/common/app/accept/",
    "/common/app/return/",
    "/common/app/retail/",
    "/prescription/app/pharmacysale/",
    "/prescription/app/pharmacysalecancel/",
    "/common/app/transfer/",
    "/common/app/transfercancel/",
    "/reference/app/verify/",
    "/common/app/verify/",
    "/wholesale/app/dispatch/",
    "/pts/app/search/",
    "/pts/app/getpackage/",
})

_LOOKUP_MAX_CODES = 5000


def _resolve_env(raw) -> tuple[str, str]:
    key = str(raw or "test").strip().lower().rstrip("/")
    if key not in ITS_ENVIRONMENTS:
        raise ValidationError("Geçersiz İTS ortamı (test veya live olmalı)")
    return ITS_ENVIRONMENTS[key]


def _resolve_endpoint(raw) -> str:
    val = str(raw or "").strip()
    if (
        not val
        or any(bad in val for bad in ("://", "..", "@", "?", "#", "\\"))
        or any(ch.isspace() for ch in val)
    ):
        raise ValidationError("Geçersiz İTS uç noktası")
    clean = "/" + val.strip("/") + "/"
    if clean not in ALLOWED_ITS_ENDPOINTS:
        raise ValidationError(f"İzin verilmeyen İTS uç noktası: {clean}")
    return clean


def _validate_credentials(d: dict) -> tuple[str, str]:
    username = str(d.get("username") or "").strip()
    password = str(d.get("password") or "")
    if len(username) < 5:
        raise ValidationError("İTS kullanıcı adı en az 5 karakter olmalıdır (GLN + 0000)")
    if not password:
        raise ValidationError("İTS parolası zorunludur")
    return username, password


def _gateway_error(
    status_code: int,
    message: str,
    *,
    error_code: str | None = None,
    upstream_status: int | None = None,
) -> GatewayError:
    extra = {}
    if error_code:
        extra["code"] = error_code
    if upstream_status is not None:
        extra["upstream_status"] = upstream_status
    return GatewayError(message, status_code=status_code, **extra)


def _fetch_its_token(base_url: str, username: str, password: str, *, use_cache: bool = True) -> str:
    if use_cache:
        cached = _get_cached_its_token(base_url, username, password)
        if cached:
            return cached
    url = f"{base_url}/token/app/token/"
    try:
        resp = requests.post(
            url,
            json={"username": username, "password": password},
            timeout=_ITS_TIMEOUT,
            allow_redirects=False,
        )
    except requests.RequestException as exc:
        logger.warning("İTS token isteği başarısız: %s", exc)
        raise _gateway_error(503, "İTS sunucusuna şu anda erişilemiyor") from exc

    if not resp.ok:
        detail = (resp.text or "").strip()[:300]
        code = "its_auth_failed" if resp.status_code in (401, 403) else "its_upstream_error"
        raise _gateway_error(
            502,
            f"İTS kimlik doğrulama hatası ({resp.status_code}): {detail}",
            error_code=code,
            upstream_status=resp.status_code,
        )

    try:
        data = resp.json()
    except ValueError as exc:
        raise _gateway_error(502, "İTS token yanıtı geçerli JSON değil") from exc

    token = data.get("token")
    if not token:
        raise _gateway_error(502, "İTS yanıtında token alanı bulunamadı")
    token_str = str(token)
    _store_cached_its_token(base_url, username, password, token_str)
    return token_str


def _forward_its_request(
    base_url: str, endpoint: str, username: str, password: str, payload: dict
) -> dict:
    used_cache = _get_cached_its_token(base_url, username, password) is not None
    token = _fetch_its_token(base_url, username, password, use_cache=True)
    url = f"{base_url}{endpoint}"
    try:
        resp = requests.post(
            url,
            json=payload,
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json",
            },
            timeout=_ITS_TIMEOUT,
            allow_redirects=False,
        )
        if resp.status_code in (401, 403) and used_cache:
            _invalidate_cached_its_token(base_url, username, password)
            token = _fetch_its_token(base_url, username, password, use_cache=False)
            resp = requests.post(
                url,
                json=payload,
                headers={
                    "Authorization": f"Bearer {token}",
                    "Content-Type": "application/json",
                },
                timeout=_ITS_TIMEOUT,
                allow_redirects=False,
            )
    except requests.RequestException as exc:
        logger.warning("İTS bildirim iletimi başarısız (%s): %s", endpoint, exc)
        raise _gateway_error(503, "İTS bildirim sunucusuna şu anda erişilemiyor") from exc

    try:
        response_data = resp.json()
    except ValueError:
        response_data = {"raw_text": resp.text}

    return {
        "status_code": resp.status_code,
        "upstream_ok": bool(resp.ok),
        "its_response": response_data,
    }


def _cell_str(v) -> str:
    if v is None or isinstance(v, bool):
        return ""
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float):
        if v != v:
            return ""
        return str(int(v)) if v.is_integer() else str(v)
    s = str(v).strip()
    if s.lower() in ("nan", "nat", "none"):
        return ""
    if s.startswith("=\"") and s.endswith("\""):
        s = s[2:-1]
    return re.sub(r"_x001[dD]_", gs1.GS, s.lstrip("'").strip())


def _parse_its_row_cells(cells: list[str]):
    for c in cells:
        if not c:
            continue
        cand = c.replace(" ", "")
        if len(cand) >= 16:
            res = gs1.parse_scan(cand)
            if res.ok and res.serial and len(res.key) == 14:
                return (res.key, res.serial, res.expiry or "", res.lot or "", cand)

    if len(cells) >= 2:
        c0 = cells[0].replace(" ", "")
        c1 = cells[1].strip()
        if c0.isdigit() and len(c0) in (8, 12, 13, 14) and 1 <= len(c1) <= 20:
            gtin = c0.zfill(14)
            bn = cells[2].strip()[:20] if len(cells) >= 3 else ""
            xd = cells[3].strip()[:10] if len(cells) >= 4 else ""
            fake_row = {"key": gtin, "serial": c1, "lot": bn, "expiry": xd, "raw": ""}
            return (gtin, c1, xd, bn, canonical_gs1(fake_row))
    return None


def _extract_its_entries_from_upload(filename: str, raw_bytes: bytes) -> list[list[str]]:
    ext = os.path.splitext(filename or "")[1].lower()
    if ext not in (".txt", ".csv", ".xlsx"):
        raise ValueError("Desteklenen dosya biçimleri: .txt, .csv, .xlsx")
    if not raw_bytes:
        raise ValueError("Dosya boş")

    if ext == ".xlsx":
        wb = load_xlsx_bytes_readonly(raw_bytes)
        try:
            if not wb.sheetnames:
                raise ValueError("Excel dosyasında sayfa bulunamadı")
            ws = wb[wb.sheetnames[0]]
            out = []
            for r in ws.iter_rows(values_only=True):
                cells = [_cell_str(x) for x in (r[:6] if r else [])]
                if any(cells):
                    out.append(cells)
                    if len(out) > MAX_UPLOAD_ROWS:
                        raise ValueError(f"Tek seferde en fazla {MAX_UPLOAD_ROWS} satır karşılaştırılabilir")
            return out
        finally:
            wb.close()

    text = None
    for enc in ("utf-8-sig", "cp1254", "latin-1"):
        try:
            text = raw_bytes.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        raise ValueError("Dosya kodlaması okunamadı")

    if ext == ".txt":
        return [[_cell_str(ln)] for ln in text.splitlines() if ln.strip()]

    sample = [ln for ln in text.splitlines()[:25] if ln.strip()]
    delim = None
    best = 0
    for cand in (";", "\t", ","):
        hits = sum(1 for ln in sample if cand in ln)
        if hits > best:
            best = hits
            delim = cand
    if not delim:
        return [[_cell_str(ln)] for ln in text.splitlines() if ln.strip()]
    out = []
    for r in csv.reader(StringIO(text), delimiter=delim):
        cells = [_cell_str(x) for x in r[:6]]
        if any(cells):
            out.append(cells)
    return out


class ItsService:
    """İTS token testi, bildirim iletimi, GTIN çözme ve karekod mutabakatı iş kuralları."""

    def __init__(
        self,
        conn_factory=None,
        its_repo_cls=ItsRepository,
        product_repo_cls=ProductRepository,
        audit_cls=AuditRepository,
    ):
        self._conn_factory = conn_factory
        self._its_repo_cls = its_repo_cls
        self._product_repo_cls = product_repo_cls
        self._audit_cls = audit_cls

    def _conn(self):
        return self._conn_factory() if self._conn_factory is not None else db.get_conn()

    @staticmethod
    def health() -> dict:
        """İTS modülü durum bilgisini döner."""
        return {"status": "ok", "mode": "integrated", "environments": ["test", "live"]}

    def test_token(self, data: dict, user_id: int) -> dict:
        """İTS sunucusuna kimlik doğrulama isteği gönderir."""
        env_label, base_url = _resolve_env(data.get("environment"))
        username, password = _validate_credentials(data)
        token = _fetch_its_token(base_url, username, password, use_cache=False)
        with self._conn() as conn:
            self._audit_cls(conn).record(
                user_id, "its_token_test", f"ortam={env_label} kullanici={username}"
            )
        return {
            "success": True,
            "message": "İTS bağlantısı ve token doğrulaması başarılı.",
            "token_preview": f"{token[:12]}...",
            "environment": env_label,
        }

    def notify_its(self, data: dict, user_id: int, user_role: str = "admin") -> dict:
        """İTS bildirim uç noktasına JSON payload iletir."""
        env_label, base_url = _resolve_env(data.get("environment"))
        if env_label == "live" and user_role != "admin":
            raise ForbiddenError("Canlı İTS ortamına bildirim göndermek için yönetici yetkisi gerekir")
        username, password = _validate_credentials(data)
        endpoint = _resolve_endpoint(data.get("endpoint"))
        payload = data.get("payload")
        if payload is None:
            payload = {}
        if not isinstance(payload, dict):
            raise ValidationError("payload bir JSON nesnesi olmalıdır")

        res = _forward_its_request(base_url, endpoint, username, password, payload)
        plist = payload.get("productList")
        prod_cnt = len(plist) if isinstance(plist, list) else 0
        with self._conn() as conn:
            self._audit_cls(conn).record(
                user_id,
                "its_bildirim_gonderildi",
                f"ortam={env_label} uc={endpoint} urun={prod_cnt} http={res['status_code']}",
            )
        return {
            "success": res["upstream_ok"],
            "status_code": res["status_code"],
            "its_response": res["its_response"],
            "data": res["its_response"],
        }

    def lookup_gtin_names(self, gtins) -> dict[str, str]:
        """Verilen barkod/GTIN listesi için katalog ürün adlarını döner."""
        if not isinstance(gtins, list):
            raise ValidationError("gtins listesi gerekli")

        clean_codes: list[str] = []
        seen: set[str] = set()
        for raw in gtins:
            c = str(raw or "").strip().replace(" ", "")
            if not c or c in seen or len(c) > 48:
                continue
            seen.add(c)
            clean_codes.append(c)
            if len(clean_codes) > _LOOKUP_MAX_CODES:
                raise ValidationError(f"Tek seferde en fazla {_LOOKUP_MAX_CODES} barkod sorgulanabilir")

        if not clean_codes:
            return {}
        with self._conn() as conn:
            return self._product_repo_cls(conn).lookup_names_by_codes(clean_codes)

    def get_session_items(self, sid: int) -> dict:
        """Oturumda sayılan tüm serili karekodları İTS bildirimi biçiminde döner."""
        with self._conn() as conn:
            repo = self._its_repo_cls(conn)
            sess = repo.get_session_header(sid)
            if not sess:
                raise NotFoundError("Oturum bulunamadı")
            rows = repo.list_serial_items_with_names(sid, sess["stock_import_id"])
            missing_gtins = [r["key"] for r in rows if not r["name"]]
            extra_names = (
                self._product_repo_cls(conn).lookup_names_by_codes(missing_gtins)
                if missing_gtins
                else {}
            )

        items = [
            {
                "gtin": r["key"],
                "sn": r["serial"],
                "xd": r["expiry"] or "",
                "bn": r["lot"] or "",
                "name": r["name"] or extra_names.get(r["key"], ""),
                "raw": canonical_gs1(r),
            }
            for r in rows
        ]
        return {
            "session": {
                "id": sess["id"],
                "name": sess["name"],
                "pharmacy_name": sess["pharmacy_name"] or "",
                "pharmacy_gln": sess["pharmacy_gln"] or "",
            },
            "total": len(items),
            "items": items,
        }

    def reconcile_session(self, sid: int, file_storage, payload: dict, user_id: int) -> dict:
        """Sayım oturumundaki karekodları dış İTS karekod listesiyle karşılaştırır."""
        raw_rows: list[list[str]] = []
        if file_storage and file_storage.filename:
            try:
                raw_rows = _extract_its_entries_from_upload(file_storage.filename, file_storage.read())
            except ValueError as e:
                raise ValidationError(str(e))
            except Exception:
                logger.exception("İTS karşılaştırma dosyası okunamadı")
                raise ValidationError("Dosya okunamadı; geçerli bir .txt, .csv veya .xlsx dosyası yükleyin")
        else:
            codes = payload.get("codes")
            text = payload.get("text")
            if isinstance(codes, list):
                raw_rows = [[_cell_str(x)] for x in codes if _cell_str(x)]
            elif isinstance(text, str) and text.strip():
                raw_rows = [[_cell_str(ln)] for ln in text.splitlines() if ln.strip()]
            else:
                raise ValidationError(
                    "Karşılaştırma için İTS karekod dosyası yükleyin veya karekod listesi girin"
                )

        if not raw_rows:
            raise ValidationError("Karşılaştırılacak İTS karekodu bulunamadı")
        if len(raw_rows) > 100_000:
            raise ValidationError("Tek seferde en fazla 100.000 satır karşılaştırılabilir")

        first_cells = raw_rows[0]
        first_folded = {re.sub(r"[^a-z0-9 ]+", "", c.lower()).strip() for c in first_cells if c}
        if first_folded & _ITS_HEADER_WORDS and _parse_its_row_cells(first_cells) is None:
            raw_rows = raw_rows[1:]

        its_map: dict[tuple[str, str], dict] = {}
        duplicate_in_its = 0
        invalid_count = 0
        for cells in raw_rows:
            parsed = _parse_its_row_cells(cells)
            if parsed is None:
                invalid_count += 1
                continue
            gtin, sn, xd, bn, raw_gs1 = parsed
            pair = (gtin, sn)
            if pair in its_map:
                duplicate_in_its += 1
                continue
            its_map[pair] = {"gtin": gtin, "sn": sn, "xd": xd, "bn": bn, "raw": raw_gs1}

        if not its_map:
            raise ValidationError("Yüklenen veride geçerli İTS karekodu (GTIN + Seri No) bulunamadı")

        with self._conn() as conn:
            repo = self._its_repo_cls(conn)
            sess = repo.get_session_header(sid)
            if not sess:
                raise NotFoundError("Oturum bulunamadı")
            c_rows = repo.list_serial_items_for_reconcile(sid)

            counted_map: dict[tuple[str, str], dict] = {}
            for r in c_rows:
                pair = (r["key"], r["serial"])
                counted_map[pair] = {
                    "gtin": r["key"],
                    "sn": r["serial"],
                    "xd": r["expiry"] or "",
                    "bn": r["lot"] or "",
                    "area": r["area"] or "",
                    "raw": canonical_gs1(r),
                }

            all_gtins = list({k[0] for k in counted_map} | {k[0] for k in its_map})
            names_map = self._product_repo_cls(conn).lookup_names_by_codes(all_gtins)
            if sess["stock_import_id"]:
                names_map.update(repo.get_stock_names_by_keys(sess["stock_import_id"], all_gtins))

            only_counted, only_its, matched = [], [], []
            for pair, item in counted_map.items():
                enriched = {**item, "name": names_map.get(item["gtin"], "")}
                if pair in its_map:
                    matched.append(enriched)
                else:
                    only_counted.append(enriched)
            for pair, item in its_map.items():
                if pair not in counted_map:
                    only_its.append({**item, "name": names_map.get(item["gtin"], "")})

            self._audit_cls(conn).record(
                user_id,
                "its_mutabakat_yapildi",
                f"oturum={sid} sayilan={len(counted_map)} its={len(its_map)} "
                f"rafta_fazla={len(only_counted)} its_fazla={len(only_its)}",
            )

        return {
            "session": {
                "id": sess["id"],
                "name": sess["name"],
                "pharmacy_name": sess["pharmacy_name"] or "",
                "pharmacy_gln": sess["pharmacy_gln"] or "",
            },
            "summary": {
                "counted_total": len(counted_map),
                "its_total": len(its_map),
                "matched_count": len(matched),
                "only_counted_count": len(only_counted),
                "only_its_count": len(only_its),
                "duplicate_in_its": duplicate_in_its,
                "invalid_count": invalid_count,
            },
            "only_counted": only_counted[:2000],
            "only_its": only_its[:2000],
            "matched": matched[:200],
        }
