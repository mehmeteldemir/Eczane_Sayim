import csv
from io import BytesIO, StringIO
import os
import re

from flask import Blueprint, g, request
from openpyxl import load_workbook
import requests

from api_report import _canonical_gs1
from common import err, login_required, ok
import db
import gs1

bp = Blueprint("its", __name__, url_prefix="/api/its")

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


class ItsGatewayError(Exception):
    def __init__(
        self,
        status_code: int,
        message: str,
        *,
        error_code: str | None = None,
        upstream_status: int | None = None,
    ):
        super().__init__(message)
        self.status_code = status_code
        self.message = message
        self.error_code = error_code
        self.upstream_status = upstream_status


def _resolve_env(raw):
    key = str(raw or "test").strip().lower().rstrip("/")
    if key not in ITS_ENVIRONMENTS:
        raise ValueError("Geçersiz İTS ortamı (test veya live olmalı)")
    return ITS_ENVIRONMENTS[key]


def _resolve_endpoint(raw):
    val = str(raw or "").strip()
    if not val or any(bad in val for bad in ("://", "..", "@", "?", "#", "\\")) or any(ch.isspace() for ch in val):
        raise ValueError("Geçersiz İTS uç noktası")
    clean = "/" + val.strip("/") + "/"
    if clean not in ALLOWED_ITS_ENDPOINTS:
        raise ValueError(f"İzin verilmeyen İTS uç noktası: {clean}")
    return clean


def _validate_credentials(d):
    username = str(d.get("username") or "").strip()
    password = str(d.get("password") or "")
    if len(username) < 5:
        raise ValueError("İTS kullanıcı adı en az 5 karakter olmalıdır (GLN + 0000)")
    if not password:
        raise ValueError("İTS parolası zorunludur")
    return username, password


def _fetch_its_token(base_url: str, username: str, password: str) -> str:
    url = f"{base_url}/token/app/token/"
    try:
        resp = requests.post(
            url,
            json={"username": username, "password": password},
            timeout=30,
        )
    except requests.RequestException as exc:
        raise ItsGatewayError(503, f"İTS sunucusuna erişilemiyor: {exc}") from exc

    if not resp.ok:
        detail = (resp.text or "").strip()[:300]
        if resp.status_code in (401, 403):
            raise ItsGatewayError(
                502,
                f"İTS kimlik doğrulama hatası ({resp.status_code}): {detail}",
                error_code="its_auth_failed",
                upstream_status=resp.status_code,
            )
        raise ItsGatewayError(
            502,
            f"İTS kimlik doğrulama hatası ({resp.status_code}): {detail}",
            error_code="its_upstream_error",
            upstream_status=resp.status_code,
        )

    try:
        data = resp.json()
    except ValueError as exc:
        raise ItsGatewayError(502, "İTS token yanıtı geçerli JSON değil") from exc

    token = data.get("token")
    if not token:
        raise ItsGatewayError(502, "İTS yanıtında token alanı bulunamadı")
    return str(token)


def _forward_its_request(base_url: str, endpoint: str, username: str, password: str, payload: dict) -> dict:
    token = _fetch_its_token(base_url, username, password)
    url = f"{base_url}{endpoint}"
    try:
        resp = requests.post(
            url,
            json=payload,
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json",
            },
            timeout=30,
        )
    except requests.RequestException as exc:
        raise ItsGatewayError(503, f"İTS bildirim iletim hatası: {exc}") from exc

    try:
        response_data = resp.json()
    except ValueError:
        response_data = {"raw_text": resp.text}

    return {
        "status_code": resp.status_code,
        "upstream_ok": bool(resp.ok),
        "its_response": response_data,
    }


@bp.get("/health")
@login_required("admin", "yetkili")
def its_health():
    return ok(status="ok", mode="integrated", environments=["test", "live"])


def _gateway_err_response(e: ItsGatewayError):
    extra = {}
    if e.error_code:
        extra["code"] = e.error_code
    if e.upstream_status is not None:
        extra["upstream_status"] = e.upstream_status
    return err(e.message, e.status_code, **extra)


@bp.post("/token")
@login_required("admin", "yetkili")
def test_token():
    d = request.get_json(silent=True) or {}
    try:
        env_label, base_url = _resolve_env(d.get("environment"))
        username, password = _validate_credentials(d)
    except ValueError as e:
        return err(str(e))

    try:
        token = _fetch_its_token(base_url, username, password)
    except ItsGatewayError as e:
        return _gateway_err_response(e)

    with db.get_conn() as conn:
        db.audit(conn, g.user["id"], "its_token_test", f"ortam={env_label} kullanici={username}")

    return ok(
        success=True,
        message="İTS bağlantısı ve token doğrulaması başarılı.",
        token_preview=f"{token[:12]}...",
        environment=env_label,
    )


@bp.post("/notify")
@login_required("admin", "yetkili")
def notify_its():
    d = request.get_json(silent=True) or {}
    try:
        env_label, base_url = _resolve_env(d.get("environment"))
        username, password = _validate_credentials(d)
        endpoint = _resolve_endpoint(d.get("endpoint"))
    except ValueError as e:
        return err(str(e))

    payload = d.get("payload")
    if payload is None:
        payload = {}
    if not isinstance(payload, dict):
        return err("payload bir JSON nesnesi olmalıdır")

    try:
        res = _forward_its_request(base_url, endpoint, username, password, payload)
    except ItsGatewayError as e:
        return _gateway_err_response(e)

    plist = payload.get("productList")
    prod_cnt = len(plist) if isinstance(plist, list) else 0
    with db.get_conn() as conn:
        db.audit(
            conn,
            g.user["id"],
            "its_bildirim_gonderildi",
            f"ortam={env_label} uc={endpoint} urun={prod_cnt} http={res['status_code']}",
        )

    return ok(
        success=res["upstream_ok"],
        status_code=res["status_code"],
        its_response=res["its_response"],
        data=res["its_response"],
    )


_LOOKUP_MAX_CODES = 5000


def _gtin_candidates(raw_code: str) -> list[str]:
    """Verilen GTIN/barkod için katalog eşleşmesinde denenecek aday anahtarları üretir."""
    code = str(raw_code or "").strip().replace(" ", "")
    if not code or len(code) > 48:
        return []
    cands: list[str] = [code]
    if code.isascii() and code.isdigit():
        if len(code) in (8, 12, 13, 14):
            z14 = code.zfill(14)
            if z14 not in cands:
                cands.append(z14)
        if len(code) == 14 and code.startswith("0"):
            ean13 = code[1:]
            if ean13 not in cands:
                cands.append(ean13)
    return cands


def _lookup_catalog_names(conn, codes: list[str]) -> dict[str, str]:
    """Verilen kodlar için `products` ve `product_barcodes` tablolarından ürün adlarını çözer."""
    code_cands: dict[str, list[str]] = {}
    all_cands: list[str] = []
    seen_cand: set[str] = set()
    for raw in codes:
        c = str(raw or "").strip().replace(" ", "")
        if not c or c in code_cands:
            continue
        cands = _gtin_candidates(c)
        if not cands:
            continue
        code_cands[c] = cands
        for cand in cands:
            if cand not in seen_cand:
                seen_cand.add(cand)
                all_cands.append(cand)

    if not all_cands:
        return {}

    alt_map: dict[str, str] = {}
    for idx in range(0, len(all_cands), 500):
        chunk = all_cands[idx:idx + 500]
        ph = ",".join("?" for _ in chunk)
        for r in conn.execute(
            f"SELECT barcode, key FROM product_barcodes WHERE barcode IN ({ph})",
            chunk,
        ):
            alt_map[r["barcode"]] = r["key"]

    prod_keys = list(dict.fromkeys(all_cands + list(alt_map.values())))
    prod_names: dict[str, str] = {}
    for idx in range(0, len(prod_keys), 500):
        chunk = prod_keys[idx:idx + 500]
        ph = ",".join("?" for _ in chunk)
        for r in conn.execute(
            f"SELECT key, name FROM products WHERE key IN ({ph})",
            chunk,
        ):
            if r["name"]:
                prod_names[r["key"]] = r["name"]

    resolved: dict[str, str] = {}
    for code, cands in code_cands.items():
        found = ""
        for cand in cands:
            if cand in prod_names:
                found = prod_names[cand]
                break
        if not found:
            for cand in cands:
                mapped_key = alt_map.get(cand)
                if mapped_key and mapped_key in prod_names:
                    found = prod_names[mapped_key]
                    break
        if found:
            resolved[code] = found
    return resolved


@bp.post("/lookup-gtins")
@login_required("admin", "yetkili")
def lookup_gtin_names():
    d = request.get_json(silent=True) or {}
    gtins = d.get("gtins")
    if not isinstance(gtins, list):
        return err("gtins listesi gerekli")

    clean_codes: list[str] = []
    seen: set[str] = set()
    for raw in gtins:
        c = str(raw or "").strip().replace(" ", "")
        if not c or c in seen:
            continue
        if len(c) > 48:
            continue
        seen.add(c)
        clean_codes.append(c)
        if len(clean_codes) > _LOOKUP_MAX_CODES:
            return err(f"Tek seferde en fazla {_LOOKUP_MAX_CODES} barkod sorgulanabilir")

    if not clean_codes:
        return ok(names={})

    with db.get_conn() as conn:
        names = _lookup_catalog_names(conn, clean_codes)
    return ok(names=names)


@bp.get("/session-items/<int:sid>")
@login_required("admin", "yetkili")
def session_its_items(sid):
    with db.get_conn() as conn:
        sess = conn.execute(
            "SELECT s.id, s.name, s.stock_import_id, ph.name AS pharmacy_name, ph.gln AS pharmacy_gln "
            "FROM count_sessions s LEFT JOIN pharmacies ph ON ph.id = s.pharmacy_id "
            "WHERE s.id = ?",
            (sid,),
        ).fetchone()
        if not sess:
            return err("Oturum bulunamadı", 404)

        rows = conn.execute(
            "SELECT ci.id, ci.key, ci.serial, ci.lot, ci.expiry, ci.raw, "
            "COALESCE(NULLIF(si.name, ''), p.name) AS name "
            "FROM count_items ci "
            "LEFT JOIN products p ON p.key = ci.key "
            "LEFT JOIN stock_items si ON si.import_id = ? AND si.key = ci.key "
            "WHERE ci.session_id=? AND ci.deleted=0 AND ci.serial IS NOT NULL "
            "ORDER BY ci.id",
            (sess["stock_import_id"], sid),
        ).fetchall()

        missing_gtins = [r["key"] for r in rows if not r["name"]]
        extra_names = _lookup_catalog_names(conn, missing_gtins) if missing_gtins else {}

    items = [
        {
            "gtin": r["key"],
            "sn": r["serial"],
            "xd": r["expiry"] or "",
            "bn": r["lot"] or "",
            "name": r["name"] or extra_names.get(r["key"], ""),
            "raw": _canonical_gs1(r),
        }
        for r in rows
    ]
    return ok(
        session={
            "id": sess["id"],
            "name": sess["name"],
            "pharmacy_name": sess["pharmacy_name"] or "",
            "pharmacy_gln": sess["pharmacy_gln"] or "",
        },
        total=len(items),
        items=items,
    )


def _cell_str(v) -> str:
    if v is None or isinstance(v, bool):
        return ""
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float):
        if v != v:  # NaN
            return ""
        return str(int(v)) if v.is_integer() else str(v)
    s = str(v).strip()
    if s.lower() in ("nan", "nat", "none"):
        return ""
    if s.startswith("=\"") and s.endswith("\""):
        s = s[2:-1]
    return re.sub(r"_x001[dD]_", gs1.GS, s.lstrip("'").strip())


def _parse_its_row_cells(cells: list[str]):
    """Satır hücrelerinden (gtin14, sn, xd, bn, raw) çıkarır; başarısızsa None döner."""
    for c in cells:
        if not c:
            continue
        cand = c.replace(" ", "")
        if len(cand) >= 16:
            res = gs1.parse_scan(cand)
            if res.ok and res.serial and len(res.key) == 14:
                return (
                    res.key,
                    res.serial,
                    res.expiry or "",
                    res.lot or "",
                    cand,
                )

    if len(cells) >= 2:
        c0 = cells[0].replace(" ", "")
        c1 = cells[1].strip()
        if c0.isdigit() and len(c0) in (8, 12, 13, 14) and 1 <= len(c1) <= 20:
            gtin = c0.zfill(14)
            bn = cells[2].strip()[:20] if len(cells) >= 3 else ""
            xd = cells[3].strip()[:10] if len(cells) >= 4 else ""
            fake_row = {"key": gtin, "serial": c1, "lot": bn, "expiry": xd, "raw": ""}
            return (gtin, c1, xd, bn, _canonical_gs1(fake_row))
    return None


def _extract_its_entries_from_upload(filename: str, raw_bytes: bytes) -> list[list[str]]:
    ext = os.path.splitext(filename or "")[1].lower()
    if ext not in (".txt", ".csv", ".xlsx", ".xlsm"):
        raise ValueError("Desteklenen dosya biçimleri: .txt, .csv, .xlsx, .xlsm")
    if not raw_bytes:
        raise ValueError("Dosya boş")

    if ext in (".xlsx", ".xlsm"):
        wb = load_workbook(BytesIO(raw_bytes), read_only=True, data_only=True)
        try:
            if not wb.sheetnames:
                raise ValueError("Excel dosyasında sayfa bulunamadı")
            ws = wb[wb.sheetnames[0]]
            out = []
            for r in ws.iter_rows(values_only=True):
                cells = [_cell_str(x) for x in (r[:6] if r else [])]
                if any(cells):
                    out.append(cells)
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


@bp.post("/reconcile/<int:sid>")
@login_required("admin", "yetkili")
def reconcile_its_session(sid):
    raw_rows: list[list[str]] = []
    f = request.files.get("file")
    if f and f.filename:
        try:
            raw_rows = _extract_its_entries_from_upload(f.filename, f.read())
        except ValueError as e:
            return err(str(e))
        except Exception as e:
            return err(f"Dosya okunamadı: {e}")
    else:
        d = request.get_json(silent=True) or {}
        codes = d.get("codes")
        text = d.get("text")
        if isinstance(codes, list):
            raw_rows = [[_cell_str(x)] for x in codes if _cell_str(x)]
        elif isinstance(text, str) and text.strip():
            raw_rows = [[_cell_str(ln)] for ln in text.splitlines() if ln.strip()]
        else:
            return err("Karşılaştırma için İTS karekod dosyası yükleyin veya karekod listesi girin")

    if not raw_rows:
        return err("Karşılaştırılacak İTS karekodu bulunamadı")
    if len(raw_rows) > 100_000:
        return err("Tek seferde en fazla 100.000 satır karşılaştırılabilir")

    # İlk satır başlık mı kontrol et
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
        its_map[pair] = {
            "gtin": gtin,
            "sn": sn,
            "xd": xd,
            "bn": bn,
            "raw": raw_gs1,
        }

    if not its_map:
        return err("Yüklenen veride geçerli İTS karekodu (GTIN + Seri No) bulunamadı")

    with db.get_conn() as conn:
        sess = conn.execute(
            "SELECT s.id, s.name, s.stock_import_id, ph.name AS pharmacy_name, ph.gln AS pharmacy_gln "
            "FROM count_sessions s LEFT JOIN pharmacies ph ON ph.id = s.pharmacy_id "
            "WHERE s.id = ?",
            (sid,),
        ).fetchone()
        if not sess:
            return err("Oturum bulunamadı", 404)

        c_rows = conn.execute(
            "SELECT ci.key, ci.serial, ci.lot, ci.expiry, ci.area, ci.raw "
            "FROM count_items ci "
            "WHERE ci.session_id=? AND ci.deleted=0 AND ci.serial IS NOT NULL "
            "ORDER BY ci.id",
            (sid,),
        ).fetchall()

        counted_map: dict[tuple[str, str], dict] = {}
        for r in c_rows:
            pair = (r["key"], r["serial"])
            counted_map[pair] = {
                "gtin": r["key"],
                "sn": r["serial"],
                "xd": r["expiry"] or "",
                "bn": r["lot"] or "",
                "area": r["area"] or "",
                "raw": _canonical_gs1(r),
            }

        all_gtins = list({k[0] for k in counted_map} | {k[0] for k in its_map})
        names_map: dict[str, str] = _lookup_catalog_names(conn, all_gtins)
        imp = sess["stock_import_id"]
        if imp:
            for idx in range(0, len(all_gtins), 500):
                chunk = all_gtins[idx:idx + 500]
                ph = ",".join("?" for _ in chunk)
                for sr in conn.execute(
                    f"SELECT key, name FROM stock_items WHERE import_id=? AND key IN ({ph})",
                    [imp] + chunk,
                ):
                    if sr["name"]:
                        names_map[sr["key"]] = sr["name"]

        only_counted = []
        only_its = []
        matched = []

        for pair, item in counted_map.items():
            enriched = {**item, "name": names_map.get(item["gtin"], "")}
            if pair in its_map:
                matched.append(enriched)
            else:
                only_counted.append(enriched)

        for pair, item in its_map.items():
            if pair not in counted_map:
                only_its.append({**item, "name": names_map.get(item["gtin"], "")})

        db.audit(
            conn,
            g.user["id"],
            "its_mutabakat_yapildi",
            f"oturum={sid} sayilan={len(counted_map)} its={len(its_map)} "
            f"rafta_fazla={len(only_counted)} its_fazla={len(only_its)}",
        )

    return ok(
        session={
            "id": sess["id"],
            "name": sess["name"],
            "pharmacy_name": sess["pharmacy_name"] or "",
            "pharmacy_gln": sess["pharmacy_gln"] or "",
        },
        summary={
            "counted_total": len(counted_map),
            "its_total": len(its_map),
            "matched_count": len(matched),
            "only_counted_count": len(only_counted),
            "only_its_count": len(only_its),
            "duplicate_in_its": duplicate_in_its,
            "invalid_count": invalid_count,
        },
        only_counted=only_counted[:2000],
        only_its=only_its[:2000],
        matched=matched[:200],
    )
