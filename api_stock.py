import os
import re
import time
import uuid
from decimal import Decimal, InvalidOperation

import pandas as pd
from flask import Blueprint, g, jsonify, request, send_file
from openpyxl import Workbook

import config
import db
import gs1
from common import err, ok, login_required

bp = Blueprint("stock", __name__, url_prefix="/api/stock")

ALLOWED_EXT = (".xlsx", ".xlsm", ".csv")
_TR = str.maketrans("çğıöşüÇĞİÖŞÜ", "cgiosuCGIOSU")

# Sütun başlığı tahmini için eş anlamlılar (Türkçe karakterden arındırılmış)
FIELDS = {
    "barcode": ["barkod", "barkod no", "gtin", "ean", "urun kodu", "stok kodu", "kod"],
    "qty": ["stok", "stok miktari", "miktar", "adet", "mevcut", "bakiye", "kalan", "stok adedi"],
    "name": ["urun adi", "urun ad", "stok adi", "ad", "adi", "isim", "urun", "aciklama", "tanim"],
    "group": ["grup", "urun grubu", "kategori", "sinif"],
    "alt_barcode": ["alternatif barkod", "barkod 2", "ikinci barkod", "alt barkod"],
    "kind": ["tur", "turu", "urun turu", "tip", "tipi", "kind"],
}


# ---------------------------------------------------------------- yardımcılar
def fold(s):
    return re.sub(r"[^a-z0-9]+", " ", str(s).translate(_TR).lower()).strip()


def cell_text(v):
    if v is None:
        return ""
    if isinstance(v, float):
        if pd.isna(v):
            return ""
        if v.is_integer():
            return str(int(v))
    s = str(v).strip()
    return "" if s.lower() in ("nan", "nat", "none") else s


def clean_barcode(v):
    s = cell_text(v).lstrip("'").replace(" ", "")
    if re.fullmatch(r"\d+(\.\d+)?[eE][+-]?\d+", s):          # 8.69954601003E+12
        try:
            s = format(Decimal(s), "f")
        except InvalidOperation:
            pass
    if re.fullmatch(r"\d+\.0+", s):                           # 8699546010012.0
        s = s.split(".")[0]
    return s


def parse_qty(v):
    s = cell_text(v).replace(" ", "")
    if s == "":
        if config.EMPTY_QTY_AS_ZERO:
            return 0
        raise ValueError("Miktar boş")
    if "," in s and "." in s:
        if s.rfind(",") > s.rfind("."):
            s = s.replace(".", "").replace(",", ".")          # 1.234,50
        else:
            s = s.replace(",", "")                            # 1,234.50
    elif "," in s:
        s = s.replace(",", ".")                               # 7,5
    elif s.count(".") > 1:
        s = s.replace(".", "")                                # 1.234.567
    try:
        d = Decimal(s)
    except InvalidOperation:
        raise ValueError(f"Miktar sayı değil: {s}")
    if not d.is_finite():
        raise ValueError(f"Miktar geçersiz: {s}")
    if d < 0:
        raise ValueError(f"Stok miktarı negatif olamaz: {s}")
    if d != d.to_integral_value():
        raise ValueError(f"Stok miktarı tam sayı olmalıdır: {s}")
    return int(d)


def read_table(path):
    if path.lower().endswith(".csv"):
        for enc in ("utf-8-sig", "cp1254"):
            try:
                return pd.read_csv(path, header=None, dtype=str, sep=None,
                                   engine="python", encoding=enc, keep_default_na=False)
            except UnicodeDecodeError:
                continue
        raise ValueError("CSV kodlaması okunamadı")
    return pd.read_excel(path, header=None, dtype=object, engine="openpyxl")


def guess_header_row(df):
    for i in range(min(20, len(df))):
        vals = [cell_text(x) for x in df.iloc[i]]
        texts = [v for v in vals if v and not re.fullmatch(r"[\d.,\-\s]+", v)]
        if len(texts) >= 2:
            return i + 1
    return 1


def guess_mapping(headers):
    folded = [fold(h) for h in headers]
    mapping, used = {}, set()
    for field, syns in FIELDS.items():                        # tam eşleşme
        for i, h in enumerate(folded):
            if i not in used and h in syns:
                mapping[field] = i
                used.add(i)
                break
    for field, syns in FIELDS.items():                        # içerir
        if field in mapping:
            continue
        for i, h in enumerate(folded):
            if i in used or not h:
                continue
            if any(len(s) >= 4 and s in h for s in syns):
                mapping[field] = i
                used.add(i)
                break
    return mapping


def cleanup_uploads():
    os.makedirs(config.UPLOAD_DIR, exist_ok=True)
    limit = time.time() - config.UPLOAD_KEEP_HOURS * 3600
    for f in os.listdir(config.UPLOAD_DIR):
        p = os.path.join(config.UPLOAD_DIR, f)
        try:
            if os.path.getmtime(p) < limit:
                os.remove(p)
        except OSError:
            pass


def find_upload(file_id):
    if not re.fullmatch(r"[0-9a-f]{32}", str(file_id or "")):
        return None
    for ext in ALLOWED_EXT:
        p = os.path.join(config.UPLOAD_DIR, file_id + ext)
        if os.path.exists(p):
            return p
    return None


def process(df, mapping, header_row, warnings_out=None):
    """Satırları doğrular. (ürünler, hatalar, birleştirilen tekrar sayısı) döner."""
    ncols = df.shape[1]

    def col(field):
        c = mapping.get(field)
        if c is None or c == "":
            return None
        c = int(c)
        if not 0 <= c < ncols:
            raise ValueError(f"Geçersiz sütun seçimi: {field}")
        return c

    c_bc, c_qty = col("barcode"), col("qty")
    if c_bc is None or c_qty is None:
        raise ValueError("Barkod ve miktar sütunları zorunludur")
    c_name, c_grp, c_alt, c_kind = col("name"), col("group"), col("alt_barcode"), col("kind")

    items, errors, dup = {}, [], 0
    for i in range(header_row, len(df)):
        row = df.iloc[i]
        xl = i + 1
        bc_text = clean_barcode(row.iloc[c_bc])
        name = cell_text(row.iloc[c_name]) if c_name is not None else ""
        qty_text = cell_text(row.iloc[c_qty])
        if not bc_text and not qty_text and not name:
            continue                                          # tamamen boş satır

        res = gs1.parse_scan(bc_text) if bc_text else None
        if res is None or not res.ok:
            errors.append({"row": xl, "barcode": bc_text,
                           "reason": (res.error if res else "Barkod boş") or "Barkod geçersiz"})
            continue
        try:
            qty = parse_qty(row.iloc[c_qty])
        except ValueError as e:
            errors.append({"row": xl, "barcode": bc_text, "reason": str(e)})
            continue

        grp = cell_text(row.iloc[c_grp]) if c_grp is not None else ""
        kind_val = None
        if c_kind is not None:
            if fold(cell_text(row.iloc[c_kind])) == "ilac":
                kind_val = "ilac"
        alt = None
        if c_alt is not None:
            at = clean_barcode(row.iloc[c_alt])
            if at:
                ar = gs1.parse_scan(at)
                if ar.ok and ar.key != res.key:
                    alt = ar.key

        key = res.key
        if key in items:
            dup += 1
            policy = config.STOCK_DUP_POLICY
            if policy == "hata":
                errors.append({"row": xl, "barcode": bc_text,
                               "reason": f"Aynı barkod tekrar ediyor (ilk satır {items[key]['row']})"})
                continue
            it = items[key]
            it["qty"] = qty if policy == "son" else it["qty"] + qty
            it["name"] = it["name"] or name
            it["grp"] = it["grp"] or grp
            it["alt"] = it["alt"] or alt
            if kind_val == "ilac":
                it["kind"] = "ilac"
        else:
            items[key] = {"name": name, "qty": qty, "grp": grp, "alt": alt,
                          "kind": kind_val, "row": xl}

        if warnings_out is not None and res.warnings:
            warnings_out.append({"row": xl, "barcode": bc_text, "warnings": list(res.warnings)})
    return items, errors, dup


def write_error_report(file_id, errors):
    wb = Workbook()
    ws = wb.active
    ws.title = "Hatalı Satırlar"
    ws.append(["Excel Satırı", "Barkod", "Neden"])
    for e in errors:
        ws.append([e["row"], e["barcode"], e["reason"]])
        for c in ws[ws.max_row]:
            if isinstance(c.value, str) and c.value[:1] in ("=", "+", "-", "@"):
                c.data_type = "s"
    ws.column_dimensions["B"].width = 24
    ws.column_dimensions["C"].width = 50
    path = os.path.join(config.UPLOAD_DIR, f"{file_id}_errors.xlsx")
    wb.save(path)


# ---------------------------------------------------------------- uç noktalar
@bp.post("/preview")
@login_required("admin", "yetkili")
def preview():
    f = request.files.get("file")
    if not f or not f.filename:
        return err("Dosya seçilmedi")
    ext = os.path.splitext(f.filename)[1].lower()
    if ext not in ALLOWED_EXT:
        return err("Yalnızca .xlsx, .xlsm veya .csv dosyaları yüklenebilir")

    cleanup_uploads()
    file_id = uuid.uuid4().hex
    path = os.path.join(config.UPLOAD_DIR, file_id + ext)
    f.save(path)
    try:
        df = read_table(path)
    except Exception as e:
        try:
            os.remove(path)
        except OSError:
            pass
        return err(f"Dosya okunamadı: {e}")
    if df.empty:
        try:
            os.remove(path)
        except OSError:
            pass
        return err("Dosya boş")

    header_row = guess_header_row(df)
    headers = [cell_text(x) for x in df.iloc[header_row - 1]]
    sample = [[cell_text(x) for x in r] for r in df.iloc[:config.PREVIEW_ROWS].values.tolist()]
    return ok(file_id=file_id, filename=f.filename, total_rows=len(df),
              header_row=header_row, headers=headers,
              mapping=guess_mapping(headers), sample=sample)


@bp.post("/import")
@login_required("admin", "yetkili")
def do_import():
    d = request.get_json(silent=True) or {}
    file_id = d.get("file_id")
    path = find_upload(file_id)
    if not path:
        return err("Dosya bulunamadı veya süresi doldu; yeniden yükleyin", 404)

    dry = bool(d.get("dry_run"))
    name = (d.get("name") or "").strip()
    if not dry and not name:
        return err("İçe aktarma için bir ad girin (ör. 'Kasım 2026 stok')")
    raw_pid = d.get("pharmacy_id")
    if raw_pid in (None, ""):
        pharmacy_id = None
    elif isinstance(raw_pid, bool):
        return err("Geçersiz eczane kimliği")
    else:
        try:
            pharmacy_id = int(raw_pid)
        except (TypeError, ValueError):
            return err("Geçersiz eczane kimliği")
    warnings = []
    try:
        header_row = int(d.get("header_row") or 1)
        df = read_table(path)
        items, errors, dup = process(df, d.get("mapping") or {}, header_row, warnings_out=warnings)
    except ValueError as e:
        return err(str(e))
    except Exception as e:
        return err(f"Dosya işlenemedi: {e}")

    summary = {
        "total_rows": max(len(df) - header_row, 0),
        "products": len(items),
        "total_qty": sum(int(i["qty"]) for i in items.values()),
        "duplicates_merged": dup,
        "error_count": len(errors),
        "errors": errors[:config.ERROR_REPORT_LIMIT],
        "warning_count": len(warnings),
        "warnings": warnings[:config.ERROR_REPORT_LIMIT],
    }
    if errors:
        write_error_report(file_id, errors)
        summary["error_report"] = f"/api/stock/error-report/{file_id}"

    if dry:
        return ok(dry_run=True, **summary)
    if errors and not d.get("skip_errors"):
        return jsonify({"ok": False,
                        "error": "Hatalı satırlar var; düzeltin veya 'hatalıları atla' seçeneğini kullanın",
                        **summary}), 422
    if not items:
        return err("İçe aktarılacak geçerli satır yok")

    with db.get_conn() as conn:
        if pharmacy_id is not None and not conn.execute(
            "SELECT 1 FROM pharmacies WHERE id=?", (pharmacy_id,)
        ).fetchone():
            return err("Seçilen eczane bulunamadı", 404)
        cur = conn.execute(
            "INSERT INTO stock_imports(name, source_file, pharmacy_id, created_by) VALUES (?,?,?,?)",
            (name, d.get("source_file"), pharmacy_id, g.user["id"]))
        imp_id = cur.lastrowid
        conn.executemany(
            "INSERT INTO stock_items(import_id, key, name, qty) VALUES (?,?,?,?)",
            [(imp_id, k, v["name"], v["qty"]) for k, v in items.items()])
        conn.executemany(
            "INSERT INTO products(key, name, kind, grp) VALUES (?,?,?,?) "
            "ON CONFLICT(key) DO UPDATE SET "
            "name = COALESCE(NULLIF(excluded.name,''), products.name), "
            "kind = CASE WHEN excluded.kind = 'ilac' THEN 'ilac' ELSE products.kind END, "
            "grp = COALESCE(NULLIF(excluded.grp,''), products.grp)",
            [(k, v["name"], v["kind"] or "urun", v["grp"]) for k, v in items.items()])
        conn.executemany(
            "INSERT OR REPLACE INTO product_barcodes(barcode, key) VALUES (?,?)",
            [(v["alt"], k) for k, v in items.items() if v["alt"]])
        db.audit(conn, g.user["id"], "stok_ice_aktarildi",
                 f"{name}: {len(items)} ürün, {len(errors)} hatalı satır atlandı")
    try:
        os.remove(path)
    except OSError:
        pass
    return ok(import_id=imp_id, **summary)


@bp.get("/error-report/<file_id>")
@login_required("admin", "yetkili")
def error_report(file_id):
    if not re.fullmatch(r"[0-9a-f]{32}", file_id):
        return err("Geçersiz kimlik", 400)
    p = os.path.join(config.UPLOAD_DIR, f"{file_id}_errors.xlsx")
    if not os.path.exists(p):
        return err("Rapor bulunamadı", 404)
    return send_file(p, as_attachment=True, download_name="hatali_satirlar.xlsx")


@bp.get("/imports")
@login_required("admin", "yetkili")
def list_imports():
    pharmacy_id = request.args.get("pharmacy_id", type=int)
    where = ""
    params = []
    if pharmacy_id:
        where = "WHERE i.pharmacy_id = ?"
        params.append(pharmacy_id)
    with db.get_conn() as conn:
        rows = conn.execute(
            "SELECT i.id, i.name, i.source_file, i.pharmacy_id, "
            "ph.name AS pharmacy_name, ph.district AS pharmacy_district, "
            "i.created_at, u.username AS created_by, "
            "(SELECT COUNT(*) FROM stock_items WHERE import_id = i.id) AS products, "
            "(SELECT COALESCE(SUM(qty),0) FROM stock_items WHERE import_id = i.id) AS total_qty, "
            "(SELECT COUNT(*) FROM count_sessions WHERE stock_import_id = i.id) AS sessions "
            "FROM stock_imports i LEFT JOIN users u ON u.id = i.created_by "
            "LEFT JOIN pharmacies ph ON ph.id = i.pharmacy_id "
            f"{where} ORDER BY i.id DESC",
            params,
        ).fetchall()
    return ok(imports=[dict(r) for r in rows])


@bp.get("/imports/<int:imp_id>")
@login_required("admin", "yetkili")
def get_import(imp_id):
    q = (request.args.get("q") or "").strip()
    limit = min(max(request.args.get("limit", 100, type=int), 1), 1000)
    offset = max(request.args.get("offset", 0, type=int), 0)
    with db.get_conn() as conn:
        meta = conn.execute("SELECT * FROM stock_imports WHERE id=?", (imp_id,)).fetchone()
        if not meta:
            return err("Kayıt bulunamadı", 404)
        where, params = "WHERE import_id = ?", [imp_id]
        if q:
            where += " AND (key LIKE ? OR name LIKE ?)"
            params += [f"%{q}%", f"%{q}%"]
        total = conn.execute(f"SELECT COUNT(*) FROM stock_items {where}", params).fetchone()[0]
        rows = conn.execute(
            f"SELECT key, name, qty FROM stock_items {where} ORDER BY name, key LIMIT ? OFFSET ?",
            params + [limit, offset]).fetchall()
    return ok(meta=dict(meta), total=total, items=[dict(r) for r in rows])


@bp.delete("/imports/<int:imp_id>")
@login_required("admin")
def delete_import(imp_id):
    with db.get_conn() as conn:
        if not conn.execute("SELECT 1 FROM stock_imports WHERE id=?", (imp_id,)).fetchone():
            return err("Kayıt bulunamadı", 404)
        if conn.execute("SELECT 1 FROM count_sessions WHERE stock_import_id=?", (imp_id,)).fetchone():
            return err("Bu stok bir sayım oturumuna bağlı, silinemez", 409)
        conn.execute("DELETE FROM stock_imports WHERE id=?", (imp_id,))
        db.audit(conn, g.user["id"], "stok_silindi", str(imp_id))
    return ok()