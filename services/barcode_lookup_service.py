"""Katalogda bulunmayan barkodları internet kaynaklarında arayıp kataloğa kaydeden servis."""
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
import html
import json
import logging
import re
import sqlite3
import threading
import time
from urllib.parse import urljoin, urlparse

import requests

import config
import db
import events
import gs1
import maintenance
from repositories.audit_repository import AuditRepository
from repositories.product_repository import ProductRepository

logger = logging.getLogger("sayim")

USER_AGENT = "SayimStokSistemi/1.0 (Eczane ve Medikal Katalog)"
DEFAULT_TIMEOUT_SEC = 4.0
MISS_CACHE_TTL_SEC = 600.0
_MAX_IN_FLIGHT = 64
_MAX_MISS_CACHE = 4096
_MAX_RESPONSE_BYTES = 1_048_576
_LOOKUP_WORKERS = 4

_ORIG_REQUESTS_GET = requests.get
_HTTP_SESSION = requests.Session()

_LD_JSON_RE = re.compile(
    r'<script[^>]*type=["\']application/ld\+json["\'][^>]*>(.*?)</script>',
    re.S | re.I,
)
_H1_RE = re.compile(r"<h1[^>]*>(.*?)</h1>", re.S | re.I)
_TAG_RE = re.compile(r"<[^>]+>")
_SPACE_RE = re.compile(r"\s+")


class BarcodeLookupService:
    """Katalogda olmayan barkodların senkron ve arka plan internet aramalarını yönetir."""

    def __init__(
        self,
        *,
        max_workers: int = _LOOKUP_WORKERS,
        max_in_flight: int = _MAX_IN_FLIGHT,
        max_miss_cache: int = _MAX_MISS_CACHE,
        miss_ttl_sec: float = MISS_CACHE_TTL_SEC,
        default_timeout_sec: float = DEFAULT_TIMEOUT_SEC,
    ):
        self.lock = threading.Lock()
        self.in_flight: set[str] = set()
        self.recent_misses: OrderedDict[str, float] = OrderedDict()
        self._max_in_flight = max_in_flight
        self._max_miss_cache = max_miss_cache
        self._miss_ttl_sec = miss_ttl_sec
        self._default_timeout_sec = default_timeout_sec
        self.executor = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="sayim-lookup")

    def reset_cache(self) -> None:
        """Arka plan arama ve meşgul önbelleğini temizler."""
        with self.lock:
            self.in_flight.clear()
            self.recent_misses.clear()

    def search_online(
        self,
        barcode: str,
        *,
        kind_hint: str | None = None,
        timeout: float | None = None,
    ) -> dict:
        """Verilen barkodu internet kaynaklarında sırayla arar ve ilk geçerli eşleşmeyi döner."""
        eff_timeout = self._default_timeout_sec if timeout is None else timeout
        catalog_key, ean = _normalize_barcode_for_lookup(barcode)
        if not ean:
            return {
                "found": False,
                "key": catalog_key,
                "ean": "",
                "source": None,
                "data": None,
                "tried_sources": [],
            }

        tried: list[str] = []
        for source_name, fn in _ordered_sources(ean, kind_hint):
            tried.append(source_name)
            try:
                hit = fn(ean, eff_timeout)
            except Exception as exc:
                logger.debug("İnternet barkod araması (%s, %s) başarısız: %s", source_name, ean, exc)
                continue
            if hit and hit.get("name"):
                return {
                    "found": True,
                    "key": catalog_key,
                    "ean": ean,
                    "source": source_name,
                    "data": hit,
                    "tried_sources": tried,
                }

        return {
            "found": False,
            "key": catalog_key,
            "ean": ean,
            "source": None,
            "data": None,
            "tried_sources": tried,
        }

    def lookup_and_register(
        self,
        barcode: str,
        *,
        kind_hint: str | None = None,
        user_id: int | None = None,
        save_to_catalog: bool = True,
        overwrite_existing: bool = False,
        timeout: float | None = None,
    ) -> dict:
        """Barkodu internette arar; bulunursa kataloğa kaydedip sonucu döner."""
        eff_timeout = self._default_timeout_sec if timeout is None else timeout
        search = self.search_online(barcode, kind_hint=kind_hint, timeout=eff_timeout)
        if not search["found"]:
            return {
                "found": False,
                "saved": False,
                "key": search["key"],
                "ean": search["ean"],
                "source": None,
                "product": None,
                "tried_sources": search["tried_sources"],
            }

        hit = search["data"]
        if not save_to_catalog:
            return {
                "found": True,
                "saved": False,
                "key": search["key"],
                "ean": search["ean"],
                "source": search["source"],
                "product": {
                    "key": search["key"],
                    "name": hit["name"],
                    "kind": "ilac" if (kind_hint == "ilac" or hit.get("kind") == "ilac") else "urun",
                    "company": hit.get("company") or "",
                    "grp": hit.get("grp") or "",
                    "reg_type": hit.get("reg_type") or "normal",
                    "cold_chain": bool(hit.get("cold_chain")),
                },
                "tried_sources": search["tried_sources"],
            }

        saved, product = _save_lookup_result(
            search["key"],
            hit,
            search["source"],
            kind_hint=kind_hint,
            user_id=user_id,
            overwrite_existing=overwrite_existing,
        )
        return {
            "found": True,
            "saved": saved,
            "key": search["key"],
            "ean": search["ean"],
            "source": search["source"],
            "product": product,
            "tried_sources": search["tried_sources"],
        }

    def _record_miss_locked(self, catalog_key: str, now_mono: float) -> None:
        cutoff = now_mono - self._miss_ttl_sec
        expired = [k for k, ts in self.recent_misses.items() if ts <= cutoff]
        for k in expired:
            self.recent_misses.pop(k, None)
        self.recent_misses.pop(catalog_key, None)
        self.recent_misses[catalog_key] = now_mono
        while len(self.recent_misses) > self._max_miss_cache:
            self.recent_misses.popitem(last=False)

    def trigger_async(
        self,
        key: str,
        *,
        kind_hint: str | None = None,
        user_id: int | None = None,
    ) -> bool:
        """Okutma hızını etkilemeden arka planda sınırlı iş havuzuyla tekil internet barkod araması başlatır."""
        if not getattr(config, "AUTO_INTERNET_LOOKUP", False):
            return False
        catalog_key, ean = _normalize_barcode_for_lookup(key)
        if not ean:
            return False

        now_mono = time.monotonic()
        with self.lock:
            last_miss = self.recent_misses.get(catalog_key)
            if last_miss is not None and (now_mono - last_miss) < self._miss_ttl_sec:
                return False
            if catalog_key in self.in_flight or len(self.in_flight) >= self._max_in_flight:
                return False
            self.in_flight.add(catalog_key)

        def _worker():
            if not maintenance.try_enter_request():
                with self.lock:
                    self.in_flight.discard(catalog_key)
                return
            try:
                result = self.lookup_and_register(
                    catalog_key,
                    kind_hint=kind_hint,
                    user_id=user_id,
                    save_to_catalog=True,
                    overwrite_existing=False,
                )
                if not result["found"]:
                    with self.lock:
                        self._record_miss_locked(catalog_key, time.monotonic())
                else:
                    logger.info(
                        "İnternetten ürün bulundu ve kataloğa eklendi: %s -> %s (%s)",
                        catalog_key,
                        result["product"]["name"],
                        result["source"],
                    )
            except Exception:
                logger.debug("Arka plan barkod araması başarısız: %s", catalog_key, exc_info=True)
            finally:
                maintenance.exit_request()
                with self.lock:
                    self.in_flight.discard(catalog_key)

        try:
            self.executor.submit(_worker)
        except RuntimeError:
            with self.lock:
                self.in_flight.discard(catalog_key)
            return False
        return True


_DEFAULT_SERVICE = BarcodeLookupService()
_LOOKUP_LOCK = _DEFAULT_SERVICE.lock
_IN_FLIGHT = _DEFAULT_SERVICE.in_flight
_RECENT_MISSES = _DEFAULT_SERVICE.recent_misses
_LOOKUP_EXECUTOR = _DEFAULT_SERVICE.executor


def reset_lookup_cache() -> None:
    """Arka plan arama önbelleğini temizler (testler için)."""
    _DEFAULT_SERVICE.reset_cache()


def _clean_text(value: str | None, max_len: int = 200) -> str:
    if not value:
        return ""
    text = html.unescape(_TAG_RE.sub(" ", str(value)))
    text = _SPACE_RE.sub(" ", text).strip()
    return text[:max_len]


def _normalize_barcode_for_lookup(raw_barcode: str) -> tuple[str, str]:
    """Girdi barkodu (katalog_key, arama_ean) çiftine dönüştürür."""
    raw = str(raw_barcode or "").strip()
    if not raw:
        return "", ""
    parsed = gs1.parse_scan(raw)
    key = parsed.key if parsed.ok else re.sub(r"\s+", "", raw)
    if not (key.isascii() and key.isdigit() and len(key) in (8, 12, 13, 14)):
        return key, ""
    catalog_key = key.zfill(14)
    if len(catalog_key) == 14 and catalog_key.startswith("0"):
        ean = catalog_key[1:]
        if len(ean) == 13 and ean.startswith("00000"):
            ean = ean[5:]
        elif len(ean) == 13 and ean.startswith("0"):
            # 12 haneli UPC-A olabilir; 13 haneli EAN-13 olarak da aranabilir
            pass
    else:
        ean = catalog_key
    return catalog_key, ean


def _detect_reg_and_cold_chain(page_text: str) -> tuple[str, int]:
    low = page_text.lower()
    reg_type = "normal"
    if "kırmızı reçete" in low or "kirmizi recete" in low:
        reg_type = "kirmizi"
    elif "yeşil reçete" in low or "yesil recete" in low:
        reg_type = "yesil"
    elif "mor reçete" in low or "mor recete" in low:
        reg_type = "mor"
    elif "turuncu reçete" in low or "turuncu recete" in low:
        reg_type = "turuncu"
    elif "kontrole tabi" in low:
        reg_type = "kontrole_tabi"
    cold_chain = 1 if ("soğuk zincir" in low or "soguk zincir" in low or "2°c - 8°c" in low or "2-8°c" in low) else 0
    return reg_type, cold_chain


def _extract_ilacprospektusu_fields(body: str) -> dict | None:
    name = ""
    grp = ""
    company = ""

    for match in _LD_JSON_RE.finditer(body):
        try:
            payload = json.loads(match.group(1))
        except (ValueError, TypeError):
            continue
        graph = payload.get("@graph") if isinstance(payload, dict) else None
        nodes = graph if isinstance(graph, list) else ([payload] if isinstance(payload, dict) else [])
        for node in nodes:
            if not isinstance(node, dict):
                continue
            ntype = str(node.get("@type") or "")
            if ntype in ("Substance", "Drug", "Product") and not name:
                name = _clean_text(node.get("name"))
                man = node.get("manufacturer")
                if isinstance(man, dict):
                    company = _clean_text(man.get("name"), 120)
                elif isinstance(man, str):
                    company = _clean_text(man, 120)
            elif ntype == "BreadcrumbList" and not grp:
                elems = node.get("itemListElement") or []
                if len(elems) >= 2 and isinstance(elems[1], dict):
                    grp = _clean_text(elems[1].get("name"), 80)

    if not name:
        h1_match = _H1_RE.search(body)
        if h1_match:
            cand = _clean_text(h1_match.group(1))
            if cand and "için sonuçlar" not in cand.lower():
                name = cand

    if not name:
        return None

    reg_type, cold_chain = _detect_reg_and_cold_chain(body)
    return {
        "name": name,
        "kind": "ilac",
        "company": company,
        "grp": grp,
        "reg_type": reg_type,
        "cold_chain": cold_chain,
    }


def _do_get(url: str, **kwargs):
    if requests.get is not _ORIG_REQUESTS_GET:
        return requests.get(url, **kwargs)
    return _HTTP_SESSION.get(url, **kwargs)


def _read_bounded_response(resp, max_bytes: int) -> tuple[str, object | None]:
    if hasattr(resp, "iter_content"):
        chunks: list[bytes] = []
        total = 0
        for chunk in resp.iter_content(chunk_size=16384):
            if not chunk:
                continue
            total += len(chunk)
            if total > max_bytes:
                raise ValueError("Yanıt boyutu izin verilen sınırı aşıyor")
            chunks.append(chunk)
        raw = b"".join(chunks)
        enc = getattr(resp, "encoding", None) or "utf-8"
        text = raw.decode(enc, errors="replace")
        return text, None
    text = getattr(resp, "text", "") or ""
    if len(text.encode("utf-8", errors="ignore")) > max_bytes:
        raise ValueError("Yanıt boyutu izin verilen sınırı aşıyor")
    return text, resp


def _safe_http_get(
    url: str,
    *,
    allowed_hosts: set[str],
    timeout: float,
    max_redirects: int = 0,
    max_bytes: int = _MAX_RESPONSE_BYTES,
) -> tuple[int, str, str, object | None] | None:
    current = url
    for _ in range(max_redirects + 1):
        parsed = urlparse(current)
        host = (parsed.hostname or "").lower()
        if parsed.scheme != "https" or host not in allowed_hosts:
            return None
        resp = _do_get(
            current,
            headers={"User-Agent": USER_AGENT},
            timeout=timeout,
            allow_redirects=False,
            stream=True,
        )
        headers = getattr(resp, "headers", None) or {}
        loc = None
        if 300 <= resp.status_code < 400:
            for k, v in headers.items():
                if str(k).lower() == "location":
                    loc = str(v)
                    break
        if loc:
            if hasattr(resp, "close"):
                resp.close()
            current = urljoin(current, loc)
            continue
        try:
            text, raw_resp = _read_bounded_response(resp, max_bytes)
            final_url = getattr(resp, "url", None) or current
            return resp.status_code, final_url, text, raw_resp
        finally:
            if hasattr(resp, "close"):
                resp.close()
    return None


def _lookup_ilacprospektusu(ean: str, timeout: float) -> dict | None:
    """Türkiye ilaç kataloğunu (ilacprospektusu.com) barkod ile sorgular."""
    url = f"https://www.ilacprospektusu.com/ara/ilac?q={ean}"
    res = _safe_http_get(
        url,
        allowed_hosts={"www.ilacprospektusu.com", "ilacprospektusu.com"},
        timeout=timeout,
        max_redirects=2,
    )
    if res is None:
        return None
    status_code, final_url, body_text, _ = res
    if status_code != 200 or "/ilac/" not in (final_url or ""):
        return None
    return _extract_ilacprospektusu_fields(body_text)


def _lookup_openfacts(ean: str, subdomain: str, timeout: float) -> dict | None:
    """Open Beauty / Food / Products Facts açık JSON API'lerini sorgular."""
    host = f"world.{subdomain}.org"
    url = (
        f"https://{host}/api/v2/product/{ean}.json"
        "?fields=product_name,product_name_tr,generic_name_tr,brands,categories"
    )
    res = _safe_http_get(url, allowed_hosts={host}, timeout=timeout, max_redirects=0)
    if res is None:
        return None
    status_code, _, body_text, raw_resp = res
    if status_code != 200:
        return None
    data = json.loads(body_text) if body_text else (raw_resp.json() if raw_resp is not None else {})
    if not isinstance(data, dict) or data.get("status") != 1:
        return None
    prod = data.get("product") or {}
    if not isinstance(prod, dict):
        return None

    raw_name = (
        prod.get("product_name_tr")
        or prod.get("product_name")
        or prod.get("generic_name_tr")
        or ""
    )
    name = _clean_text(raw_name, 160)
    if not name:
        return None
    company = _clean_text(prod.get("brands"), 120)
    raw_cats = _clean_text(prod.get("categories"), 120)
    grp = raw_cats.split(",")[0].strip()[:80] if raw_cats else ""
    return {
        "name": name,
        "kind": "urun",
        "company": company,
        "grp": grp,
        "reg_type": "normal",
        "cold_chain": 0,
    }


def _lookup_upcitemdb(ean: str, timeout: float) -> dict | None:
    """UPCitemdb açık deneme API'sini uluslararası EAN/UPC ürünleri için sorgular."""
    url = f"https://api.upcitemdb.com/prod/trial/lookup?upc={ean}"
    res = _safe_http_get(url, allowed_hosts={"api.upcitemdb.com"}, timeout=timeout, max_redirects=0)
    if res is None:
        return None
    status_code, _, body_text, raw_resp = res
    if status_code != 200:
        return None
    data = json.loads(body_text) if body_text else (raw_resp.json() if raw_resp is not None else {})
    items = data.get("items") if isinstance(data, dict) else None
    if not items or not isinstance(items, list):
        return None
    first = items[0] if isinstance(items[0], dict) else {}
    name = _clean_text(first.get("title"), 160)
    if not name:
        return None
    company = _clean_text(first.get("brand"), 120)
    raw_cat = _clean_text(first.get("category"), 120)
    grp = raw_cat.split(">")[-1].strip()[:80] if raw_cat else ""
    return {
        "name": name,
        "kind": "urun",
        "company": company,
        "grp": grp,
        "reg_type": "normal",
        "cold_chain": 0,
    }


def _ordered_sources(ean: str, kind_hint: str | None) -> list[tuple[str, callable]]:
    ilac_src = ("ilacprospektusu", _lookup_ilacprospektusu)
    beauty_src = ("openbeautyfacts", lambda code, t: _lookup_openfacts(code, "openbeautyfacts", t))
    food_src = ("openfoodfacts", lambda code, t: _lookup_openfacts(code, "openfoodfacts", t))
    products_src = ("openproductsfacts", lambda code, t: _lookup_openfacts(code, "openproductsfacts", t))
    upc_src = ("upcitemdb", _lookup_upcitemdb)

    if kind_hint == "ilac" or ean.startswith("869"):
        return [ilac_src, beauty_src, food_src, products_src, upc_src]
    return [beauty_src, food_src, products_src, upc_src, ilac_src]


def search_barcode_online(
    barcode: str,
    *,
    kind_hint: str | None = None,
    timeout: float = DEFAULT_TIMEOUT_SEC,
) -> dict:
    """Verilen barkodu internet kaynaklarında sırayla arar ve ilk geçerli eşleşmeyi döner."""
    return _DEFAULT_SERVICE.search_online(barcode, kind_hint=kind_hint, timeout=timeout)


def _save_lookup_result(
    catalog_key: str,
    hit: dict,
    source: str,
    *,
    kind_hint: str | None = None,
    user_id: int | None = None,
    overwrite_existing: bool = False,
) -> tuple[bool, dict]:
    """İnternetten bulunan ürün bilgisini kataloğa kaydeder veya eksik alanları tamamlar."""
    final_kind = "ilac" if (kind_hint == "ilac" or hit.get("kind") == "ilac") else "urun"
    with db.get_conn(immediate=True) as conn:
        repo = ProductRepository(conn)
        existing = repo.get_by_key(catalog_key)
        if existing is None:
            try:
                repo.insert(
                    catalog_key,
                    hit["name"],
                    final_kind,
                    hit.get("grp") or None,
                    hit.get("company") or None,
                    None,
                    None,
                    hit.get("reg_type") or "normal",
                    int(hit.get("cold_chain") or 0),
                )
                saved = True
            except sqlite3.IntegrityError:
                existing = repo.get_by_key(catalog_key)
                saved = False
        if existing is not None:
            has_name = bool((existing["name"] or "").strip())
            if has_name and not overwrite_existing:
                saved = False
            else:
                new_name = hit["name"] if (overwrite_existing or not has_name) else existing["name"]
                new_kind = "ilac" if (existing["kind"] == "ilac" or final_kind == "ilac") else "urun"
                new_grp = (
                    (hit.get("grp") or existing["grp"])
                    if overwrite_existing
                    else (existing["grp"] or hit.get("grp") or None)
                )
                new_company = (
                    (hit.get("company") or existing["company"])
                    if overwrite_existing
                    else (existing["company"] or hit.get("company") or None)
                )
                cur_reg = existing["reg_type"] or "normal"
                new_reg = (
                    (hit.get("reg_type") or cur_reg)
                    if (overwrite_existing or cur_reg == "normal")
                    else cur_reg
                )
                new_cold = 1 if (existing["cold_chain"] or hit.get("cold_chain")) else 0
                repo.update(
                    catalog_key,
                    new_name,
                    new_kind,
                    new_grp,
                    new_company,
                    existing["price"],
                    existing["price_updated_at"],
                    new_reg,
                    new_cold,
                )
                saved = True

        row = repo.get_by_key(catalog_key)
        barcodes = repo.barcodes_map([catalog_key]).get(catalog_key, [])
        if saved:
            AuditRepository(conn).record(
                user_id,
                "katalog_internet_eklendi",
                f"{catalog_key} — {row['name']} (kaynak={source})"[:240],
            )

    product_dict = {
        "key": row["key"],
        "name": row["name"] or "",
        "kind": row["kind"],
        "grp": row["grp"] or "",
        "company": row["company"] or "",
        "price": row["price"],
        "price_updated_at": row["price_updated_at"] or "",
        "reg_type": row["reg_type"] or "normal",
        "cold_chain": bool(row["cold_chain"]),
        "created_at": row["created_at"],
        "barcodes": barcodes,
    }
    if saved:
        events.publish("catalog_updated", key=catalog_key, name=product_dict["name"], source=source)
    return saved, product_dict


def lookup_and_register_barcode(
    barcode: str,
    *,
    kind_hint: str | None = None,
    user_id: int | None = None,
    save_to_catalog: bool = True,
    overwrite_existing: bool = False,
    timeout: float = DEFAULT_TIMEOUT_SEC,
) -> dict:
    """Barkodu internette arar; bulunursa kataloğa kaydedip sonucu döner."""
    return _DEFAULT_SERVICE.lookup_and_register(
        barcode,
        kind_hint=kind_hint,
        user_id=user_id,
        save_to_catalog=save_to_catalog,
        overwrite_existing=overwrite_existing,
        timeout=timeout,
    )


def _record_miss_locked(catalog_key: str, now_mono: float) -> None:
    _DEFAULT_SERVICE._record_miss_locked(catalog_key, now_mono)


def trigger_async_barcode_lookup(
    key: str,
    *,
    kind_hint: str | None = None,
    user_id: int | None = None,
) -> bool:
    """Okutma hızını etkilemeden arka planda sınırlı iş havuzuyla tekil internet barkod araması başlatır."""
    return _DEFAULT_SERVICE.trigger_async(key, kind_hint=kind_hint, user_id=user_id)
