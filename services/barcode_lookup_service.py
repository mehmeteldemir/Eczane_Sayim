"""Katalogda bulunmayan barkodları internet kaynaklarında arayıp kataloğa kaydeden servis."""
import html
import json
import logging
import re
import threading
import time

import requests

import config
import db
import events
import gs1
from repositories.audit_repository import AuditRepository
from repositories.product_repository import ProductRepository

logger = logging.getLogger("sayim")

USER_AGENT = "SayimStokSistemi/1.0 (Eczane ve Medikal Katalog)"
DEFAULT_TIMEOUT_SEC = 4.0
MISS_CACHE_TTL_SEC = 600.0

_LOOKUP_LOCK = threading.Lock()
_IN_FLIGHT: set[str] = set()
_RECENT_MISSES: dict[str, float] = {}

_LD_JSON_RE = re.compile(
    r'<script[^>]*type=["\']application/ld\+json["\'][^>]*>(.*?)</script>',
    re.S | re.I,
)
_H1_RE = re.compile(r"<h1[^>]*>(.*?)</h1>", re.S | re.I)
_TAG_RE = re.compile(r"<[^>]+>")
_SPACE_RE = re.compile(r"\s+")


def reset_lookup_cache() -> None:
    """Arka plan arama önbelleğini temizler (testler için)."""
    with _LOOKUP_LOCK:
        _IN_FLIGHT.clear()
        _RECENT_MISSES.clear()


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


def _lookup_ilacprospektusu(ean: str, timeout: float) -> dict | None:
    """Türkiye ilaç kataloğunu (ilacprospektusu.com) barkod ile sorgular."""
    url = f"https://www.ilacprospektusu.com/ara/ilac?q={ean}"
    resp = requests.get(url, headers={"User-Agent": USER_AGENT}, timeout=timeout, allow_redirects=True)
    if resp.status_code != 200:
        return None
    if "/ilac/" not in (resp.url or ""):
        return None
    return _extract_ilacprospektusu_fields(resp.text)


def _lookup_openfacts(ean: str, subdomain: str, timeout: float) -> dict | None:
    """Open Beauty / Food / Products Facts açık JSON API'lerini sorgular."""
    url = (
        f"https://world.{subdomain}.org/api/v2/product/{ean}.json"
        "?fields=product_name,product_name_tr,generic_name_tr,brands,categories"
    )
    resp = requests.get(url, headers={"User-Agent": USER_AGENT}, timeout=timeout)
    if resp.status_code != 200:
        return None
    data = resp.json()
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
    resp = requests.get(url, headers={"User-Agent": USER_AGENT}, timeout=timeout)
    if resp.status_code != 200:
        return None
    data = resp.json()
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
            hit = fn(ean, timeout)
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
    with db.get_conn() as conn:
        repo = ProductRepository(conn)
        existing = repo.get_by_key(catalog_key)
        if existing is None:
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
        else:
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
    search = search_barcode_online(barcode, kind_hint=kind_hint, timeout=timeout)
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


def trigger_async_barcode_lookup(
    key: str,
    *,
    kind_hint: str | None = None,
    user_id: int | None = None,
) -> bool:
    """Okutma hızını etkilemeden arka planda tekil internet barkod araması başlatır."""
    if not getattr(config, "AUTO_INTERNET_LOOKUP", False):
        return False
    catalog_key, ean = _normalize_barcode_for_lookup(key)
    if not ean:
        return False

    now_mono = time.monotonic()
    with _LOOKUP_LOCK:
        last_miss = _RECENT_MISSES.get(catalog_key)
        if last_miss is not None and (now_mono - last_miss) < MISS_CACHE_TTL_SEC:
            return False
        if catalog_key in _IN_FLIGHT:
            return False
        _IN_FLIGHT.add(catalog_key)

    def _worker():
        try:
            result = lookup_and_register_barcode(
                catalog_key,
                kind_hint=kind_hint,
                user_id=user_id,
                save_to_catalog=True,
                overwrite_existing=False,
            )
            if not result["found"]:
                with _LOOKUP_LOCK:
                    _RECENT_MISSES[catalog_key] = time.monotonic()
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
            with _LOOKUP_LOCK:
                _IN_FLIGHT.discard(catalog_key)

    threading.Thread(target=_worker, name=f"sayim-lookup-{catalog_key[-6:]}", daemon=True).start()
    return True
