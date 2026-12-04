import io
import sqlite3

from openpyxl import Workbook, load_workbook

import config
import db
from tests.api_helpers import _auth, _create_user_and_login, _make_gtin14


def test_stock_import_xlsx_csv_warnings_kind_and_delete_guard(env):
    c = env["client"]
    at = env["admin_token"]

    g_drug = _make_gtin14("0869954601001")
    g_prod = _make_gtin14("0869954601002")

    wb = Workbook()
    ws = wb.active
    ws.append(["Barkod", "Ürün Adı", "Stok", "Grup", "Tür"])
    ws.append([g_drug, "PARACETAMOL 500MG", 10, "İlaç", "ilac"])
    ws.append([g_drug, "PARACETAMOL 500MG", 5, "İlaç", "ilac"])  # birleşir -> 15
    ws.append([g_prod, "TERMOMETRE", "4,00", "Medikal", "urun"])
    ws.append(["=BADFORMULA", "HATALI ÜRÜN", "abc", "Diğer", "urun"])
    ws.cell(ws.max_row, 1).data_type = "s"
    ws.append(["ERR-DEC", "ONDALIKLI", "4,5", "Diğer", "urun"])
    ws.append(["ERR-NEG", "NEGATİF", "-3", "Diğer", "urun"])
    ws.append(["IC-KOD-1", "İÇ KODLU", 3, "Diğer", ""])
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)

    prev = c.post(
        "/api/stock/preview",
        headers=_auth(at),
        data={"file": (buf, "stok.xlsx")},
        content_type="multipart/form-data",
    ).get_json()
    assert prev["ok"] is True
    assert prev["mapping"]["kind"] == 4

    dry = c.post(
        "/api/stock/import",
        headers=_auth(at),
        json={
            "file_id": prev["file_id"],
            "mapping": prev["mapping"],
            "header_row": prev["header_row"],
            "name": "Kasım Stok",
            "dry_run": True,
        },
    ).get_json()
    assert dry["ok"] is True
    assert dry["products"] == 3
    assert dry["total_qty"] == 22
    assert dry["duplicates_merged"] == 1
    assert dry["error_count"] == 3
    assert dry["warning_count"] >= 1  # IC-KOD-1 standart dışı barkod uyarısı

    # Hata raporu formül enjeksiyonu koruması
    err_resp = c.get(dry["error_report"], headers=_auth(at))
    assert err_resp.status_code == 200
    ewb = load_workbook(io.BytesIO(err_resp.data))
    ews = ewb.active
    assert ews.cell(2, 2).data_type in ("s", "inlineStr")
    assert ews.cell(2, 2).value == "=BADFORMULA"

    # skip_errors olmadan 422
    fail_imp = c.post(
        "/api/stock/import",
        headers=_auth(at),
        json={
            "file_id": prev["file_id"],
            "mapping": prev["mapping"],
            "header_row": prev["header_row"],
            "name": "Kasım Stok",
        },
    )
    assert fail_imp.status_code == 422

    # skip_errors=True ile kaydet
    imp = c.post(
        "/api/stock/import",
        headers=_auth(at),
        json={
            "file_id": prev["file_id"],
            "mapping": prev["mapping"],
            "header_row": prev["header_row"],
            "name": "Kasım Stok",
            "source_file": "stok.xlsx",
            "skip_errors": True,
        },
    ).get_json()
    assert imp["ok"] is True
    imp_id = imp["import_id"]

    # CSV preview testi
    csv_bytes = io.BytesIO(f"Barkod;Miktar;Ad\n{g_prod};2;TERMOMETRE\n".encode())
    csv_prev = c.post(
        "/api/stock/preview",
        headers=_auth(at),
        data={"file": (csv_bytes, "stok.csv")},
        content_type="multipart/form-data",
    ).get_json()
    assert csv_prev["ok"] is True

    # Oturuma bağlanan stok silinemez
    s = c.post(
        "/api/sessions",
        headers=_auth(at),
        json={"name": "S1", "stock_import_id": imp_id, "pharmacy_id": env["pharmacy_id"]},
    ).get_json()
    assert c.delete(f"/api/stock/imports/{imp_id}", headers=_auth(at)).status_code == 409

    # Boş oturum silinince stok da silinebilir
    assert c.delete(f"/api/sessions/{s['id']}", headers=_auth(at)).status_code == 200
    assert c.delete(f"/api/stock/imports/{imp_id}", headers=_auth(at)).status_code == 200


def test_products_bulk_import_price_update_export_and_rbac(env):
    c = env["client"]
    at = env["admin_token"]
    _, yt = _create_user_and_login(c, at, "kat_yetkili", "yetkili")
    _, st = _create_user_and_login(c, at, "kat_sayimci", "sayimci")

    g_ilac_1 = _make_gtin14("0869954601011")
    g_ilac_2 = _make_gtin14("0869954601012")
    g_alt = _make_gtin14("0869954601099")
    g_urun = _make_gtin14("0869954601021")

    # Sayımci tüm ürün uç noktalarından engellenmeli
    assert c.get("/api/products", headers=_auth(st)).status_code == 403
    assert c.post("/api/products", headers=_auth(st), json={"barcode": g_urun, "name": "Yasak"}).status_code == 403
    assert c.patch(f"/api/products/{g_urun}", headers=_auth(st), json={"name": "Yasak"}).status_code == 403
    assert c.post("/api/products/import/preview", headers=_auth(st), json={}).status_code == 403
    assert c.post("/api/products/import", headers=_auth(st), json={}).status_code == 403
    assert c.get("/api/products/export", headers=_auth(st)).status_code == 403

    # Tekli ürün oluşturma + validasyon + çakışma kontrolü
    assert c.post(
        "/api/products",
        headers=_auth(yt),
        json={"barcode": g_urun, "name": "Negatif", "price": "-5"},
    ).status_code == 400

    p_create = c.post(
        "/api/products",
        headers=_auth(yt),
        json={
            "barcode": g_urun,
            "name": "DERMA KREM 100 ML",
            "kind": "urun",
            "company": "MEDİKO",
            "grp": "Dermokozmetik",
            "price": "100,00",
            "alt_barcode": g_alt,
        },
    )
    assert p_create.status_code == 201
    prod_u = p_create.get_json()["product"]
    assert prod_u["price"] == 100.0
    assert prod_u["company"] == "MEDİKO"
    assert prod_u["price_updated_at"]
    assert g_alt in prod_u["barcodes"]
    assert c.post(
        "/api/products",
        headers=_auth(yt),
        json={"barcode": g_urun, "name": "Tekrar"},
    ).status_code == 409

    # Çok sayfalı Excel (DİKKAT! + Sayfa1) önizleme ve sayfa değiştirme
    wb = Workbook()
    ws_warn = wb.active
    ws_warn.title = "DİKKAT!"
    ws_warn.append(["TİTCK DUYURU METNİ"])
    ws_warn.append(["Lütfen diğer sayfaya bakınız."])

    ws_data = wb.create_sheet("Sayfa1")
    ws_data.append(["Barkod", "Ürün Adı", "Firma", "Fiyat"])
    ws_data.append([g_ilac_1, "ERMETİN 3 MG TABLET", "=FORMULA_FIRMA", "359,66 TL"])
    ws_data.append([g_ilac_2, "GELTRO 75 MG TABLET", "NOBEL İLAÇ", "1.200,00"])
    ws_data.append([g_ilac_1, "ERMETİN 3 MG TABLET", "WORLD MEDICINE", "359,66"])  # dosya içi tekrar
    ws_data.append(["BAD-NEG-PRICE", "HATALI ÜRÜN", "FİRMA", "-10"])

    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    prev = c.post(
        "/api/products/import/preview",
        headers=_auth(at),
        data={"file": (buf, "katalog.xlsx")},
        content_type="multipart/form-data",
    ).get_json()
    assert prev["ok"] is True
    assert prev["sheet_name"] == "Sayfa1"
    assert [s["name"] for s in prev["sheets"]] == ["DİKKAT!", "Sayfa1"]
    assert prev["mapping"]["barcode"] == 0
    assert prev["mapping"]["name"] == 1
    assert prev["mapping"]["company"] == 2
    assert prev["mapping"]["price"] == 3

    # JSON ile sayfa değiştirme
    sw_warn = c.post(
        "/api/products/import/preview",
        headers=_auth(at),
        json={"file_id": prev["file_id"], "sheet_name": "DİKKAT!"},
    ).get_json()
    assert sw_warn["sheet_name"] == "DİKKAT!"
    sw_back = c.post(
        "/api/products/import/preview",
        headers=_auth(at),
        json={"file_id": prev["file_id"], "sheet_name": "Sayfa1", "header_row": 1},
    ).get_json()
    assert sw_back["sheet_name"] == "Sayfa1"

    # Dry-run & skip_errors olmadan 422 + hata raporu indirme
    dry_up = c.post(
        "/api/products/import",
        headers=_auth(at),
        json={
            "file_id": prev["file_id"],
            "sheet_name": "Sayfa1",
            "header_row": 1,
            "mapping": prev["mapping"],
            "mode": "upsert",
            "default_kind": "ilac",
            "dry_run": True,
        },
    ).get_json()
    assert dry_up["ok"] is True
    assert dry_up["new_count"] == 2
    assert dry_up["duplicates_in_file"] == 1
    assert dry_up["error_count"] == 1
    assert "error_report" in dry_up

    err_dl = c.get(dry_up["error_report"], headers=_auth(at))
    assert err_dl.status_code == 200

    blocked = c.post(
        "/api/products/import",
        headers=_auth(at),
        json={
            "file_id": prev["file_id"],
            "sheet_name": "Sayfa1",
            "header_row": 1,
            "mapping": prev["mapping"],
            "mode": "upsert",
            "default_kind": "ilac",
        },
    )
    assert blocked.status_code == 422

    # skip_errors=True ile kaydet
    saved_up = c.post(
        "/api/products/import",
        headers=_auth(at),
        json={
            "file_id": prev["file_id"],
            "sheet_name": "Sayfa1",
            "header_row": 1,
            "mapping": prev["mapping"],
            "mode": "upsert",
            "default_kind": "ilac",
            "skip_errors": True,
        },
    ).get_json()
    assert saved_up["ok"] is True
    assert saved_up["new_count"] == 2

    # Sadece Fiyat Güncelleme (ana barkod + alternatif barkod + katalogda yok)
    wb_pr = Workbook()
    ws_pr = wb_pr.active
    ws_pr.append(["Barkod", "Fiyat"])
    ws_pr.append([g_ilac_2, "1500,50"])     # ana barkoddan güncelleme
    ws_pr.append([g_alt, "120,00"])         # alternatif barkod -> g_urun fiyatını günceller
    ws_pr.append(["9999999999999", "88,00"])  # katalogda yok, eklenmemeli
    buf2 = io.BytesIO()
    wb_pr.save(buf2)
    buf2.seek(0)
    prev2 = c.post(
        "/api/products/import/preview",
        headers=_auth(yt),
        data={"file": (buf2, "fiyatlar.xlsx")},
        content_type="multipart/form-data",
    ).get_json()
    dry_pr = c.post(
        "/api/products/import",
        headers=_auth(yt),
        json={
            "file_id": prev2["file_id"],
            "sheet_name": prev2["sheet_name"],
            "header_row": prev2["header_row"],
            "mapping": prev2["mapping"],
            "mode": "price_only",
            "dry_run": True,
        },
    ).get_json()
    assert dry_pr["price_changed_count"] == 2
    assert dry_pr["not_found_count"] == 1

    res_pr = c.post(
        "/api/products/import",
        headers=_auth(yt),
        json={
            "file_id": prev2["file_id"],
            "sheet_name": prev2["sheet_name"],
            "header_row": prev2["header_row"],
            "mapping": prev2["mapping"],
            "mode": "price_only",
        },
    ).get_json()
    assert res_pr["ok"] is True
    assert res_pr["price_changed_count"] == 2
    # Bilinmeyen barkod eklenmemiş olmalı
    assert c.get("/api/products?q=9999999999999", headers=_auth(at)).get_json()["total"] == 0

    # Kaldırılan bulk-price uç noktası 404/405 dönmeli
    assert c.post(
        "/api/products/bulk-price",
        headers=_auth(at),
        json={"operation": "percent", "value": "10", "kind": "ilac", "dry_run": True},
    ).status_code in (404, 405)

    listed = {p["key"]: p for p in c.get("/api/products?has_price=1", headers=_auth(at)).get_json()["items"]}
    assert listed[g_ilac_1]["price"] == 359.66
    assert listed[g_ilac_2]["price"] == 1500.5
    assert listed[g_urun]["price"] == 120.0

    # Katalog Excel dışa aktarımı ve formül enjeksiyon koruması (fiyat sütunu kaldırıldı)
    exp = c.get("/api/products/export", headers=_auth(at))
    assert exp.status_code == 200
    ewb = load_workbook(io.BytesIO(exp.data))
    ews = ewb["Ürün Kataloğu"]
    assert [ews.cell(1, i).value for i in range(1, 9)] == [
        "Barkod", "Ürün Adı", "Firma", "Grup", "Tür", "Alternatif Barkodlar", "Reçete / Mevzuat", "Soğuk Zincir"
    ]
    row_by_bc = {ews.cell(r, 1).value: r for r in range(2, ews.max_row + 1)}
    assert ews.cell(row_by_bc[g_ilac_1], 3).data_type in ("s", "inlineStr")

    # Sayım raporunda fiyat/fark tutarları Excel çıktısında olmamalı
    wb_s = Workbook()
    ws_s = wb_s.active
    ws_s.append(["Barkod", "Ürün Adı", "Stok"])
    ws_s.append([g_urun, "DERMA KREM 100 ML", 5])
    buf_s = io.BytesIO()
    wb_s.save(buf_s)
    buf_s.seek(0)
    prev_s = c.post(
        "/api/stock/preview",
        headers=_auth(at),
        data={"file": (buf_s, "fiyat_stok.xlsx")},
        content_type="multipart/form-data",
    ).get_json()
    imp_s = c.post(
        "/api/stock/import",
        headers=_auth(at),
        json={
            "file_id": prev_s["file_id"],
            "mapping": prev_s["mapping"],
            "header_row": prev_s["header_row"],
            "name": "Fiyatlı Stok",
            "pharmacy_id": env["pharmacy_id"],
        },
    ).get_json()["import_id"]
    sid = c.post(
        "/api/sessions",
        headers=_auth(at),
        json={"name": "Fiyatlı Sayım", "pharmacy_id": env["pharmacy_id"], "stock_import_id": imp_s},
    ).get_json()["id"]
    c.post(f"/api/sessions/{sid}/scan", headers=_auth(at), json={"raw": g_urun, "qty": 3})

    rep = c.get(f"/api/sessions/{sid}/report", headers=_auth(at)).get_json()
    assert rep["summary"]["priced_products"] == 1

    rep_xlsx = load_workbook(io.BytesIO(c.get(f"/api/sessions/{sid}/report/export", headers=_auth(at)).data))
    k_ws = rep_xlsx["Karşılaştırma"]
    k_headers = [k_ws.cell(1, i).value for i in range(1, k_ws.max_column + 1)]
    assert "Birim Fiyat (TL)" not in k_headers
    assert "Fark Tutarı (TL)" not in k_headers

    # Eski products tablosu migrasyon kontrolü
    legacy_prod_db = env["tmp_path"] / "legacy_products.db"
    lconn = sqlite3.connect(str(legacy_prod_db))
    lconn.executescript(
        """
        CREATE TABLE users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT UNIQUE NOT NULL,
            full_name TEXT,
            password_hash TEXT NOT NULL,
            role TEXT NOT NULL,
            active INTEGER NOT NULL DEFAULT 1,
            must_change_password INTEGER NOT NULL DEFAULT 0,
            failed_logins INTEGER NOT NULL DEFAULT 0,
            locked_until TEXT,
            created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
        );
        CREATE TABLE products (
            key TEXT PRIMARY KEY,
            name TEXT,
            kind TEXT NOT NULL DEFAULT 'urun',
            grp TEXT,
            created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
        );
        """
    )
    lconn.commit()
    lconn.close()

    old_path = config.DB_PATH
    config.DB_PATH = str(legacy_prod_db)
    try:
        db.init_db()
        with db.get_conn() as conn:
            pcols = {r[1] for r in conn.execute("PRAGMA table_info(products)").fetchall()}
            assert {"company", "price", "price_updated_at"}.issubset(pcols)
    finally:
        config.DB_PATH = old_path


def test_products_single_and_bulk_delete_rbac_cascade_and_audit(env):
    c = env["client"]
    at = env["admin_token"]
    _, yt = _create_user_and_login(c, at, "del_yetkili", "yetkili")
    _, st = _create_user_and_login(c, at, "del_sayimci", "sayimci")

    g1 = _make_gtin14("0869954609001")
    g2 = _make_gtin14("0869954609002")
    g3 = _make_gtin14("0869954609003")
    g1_alt = _make_gtin14("0869954609091")
    g2_alt = _make_gtin14("0869954609092")

    for bc, nm, alt in ((g1, "SILINECEK URUN 1", g1_alt), (g2, "SILINECEK URUN 2", g2_alt), (g3, "SILINECEK URUN 3", "")):
        r = c.post("/api/products", headers=_auth(yt), json={"barcode": bc, "name": nm, "alt_barcode": alt})
        assert r.status_code == 201

    # Sayimci delete yetkisine sahip olmamali
    assert c.delete(f"/api/products/{g1}", headers=_auth(st)).status_code == 403
    assert c.post("/api/products/bulk-delete", headers=_auth(st), json={"keys": [g1]}).status_code == 403

    # Tekli silme + cascade alt barkod + ikinci denemede 404
    d1 = c.delete(f"/api/products/{g1}", headers=_auth(yt))
    assert d1.status_code == 200
    assert d1.get_json()["deleted"] == g1
    assert c.delete(f"/api/products/{g1}", headers=_auth(yt)).status_code == 404

    with db.get_conn() as conn:
        assert conn.execute("SELECT 1 FROM products WHERE key=?", (g1,)).fetchone() is None
        assert conn.execute("SELECT 1 FROM product_barcodes WHERE barcode=?", (g1_alt,)).fetchone() is None
        a1 = conn.execute("SELECT action, detail FROM audit_log WHERE action='urun_silindi' ORDER BY id DESC LIMIT 1").fetchone()
        assert a1 and g1 in a1["detail"]

    # Toplu silme dogrulama hatalari
    assert c.post("/api/products/bulk-delete", headers=_auth(at), json={}).status_code == 400
    assert c.post("/api/products/bulk-delete", headers=_auth(at), json={"keys": []}).status_code == 400
    assert c.post("/api/products/bulk-delete", headers=_auth(at), json={"keys": [123]}).status_code == 400
    assert c.post("/api/products/bulk-delete", headers=_auth(at), json={"keys": ["YOK_KEY"]}).status_code == 404

    # Toplu silme + cascade alt barkod + audit log
    bd = c.post("/api/products/bulk-delete", headers=_auth(at), json={"keys": [g2, g3, "YOK_KEY"]})
    assert bd.status_code == 200
    assert bd.get_json()["deleted"] == 2

    with db.get_conn() as conn:
        assert conn.execute("SELECT COUNT(*) FROM products WHERE key IN (?,?)", (g2, g3)).fetchone()[0] == 0
        assert conn.execute("SELECT 1 FROM product_barcodes WHERE barcode=?", (g2_alt,)).fetchone() is None
        a2 = conn.execute("SELECT action, detail FROM audit_log WHERE action='urun_toplu_silindi' ORDER BY id DESC LIMIT 1").fetchone()
        assert a2 and "2 ürün" in a2["detail"]


def test_internet_barcode_lookup_and_auto_register(env, monkeypatch):
    import time
    import requests
    from services import barcode_lookup_service as bls

    c = env["client"]
    at = env["admin_token"]
    _, st = _create_user_and_login(c, at, "net_sayimci", "sayimci")

    # RBAC ve boş barkod doğrulaması
    assert c.post("/api/products/lookup-internet", headers=_auth(st), json={"barcode": "8699525090010"}).status_code == 403
    assert c.post("/api/products/lookup-internet", headers=_auth(at), json={"barcode": ""}).status_code == 400

    class FakeResp:
        def __init__(self, status_code=200, url="", text="", json_data=None):
            self.status_code = status_code
            self.url = url
            self.text = text
            self._json = json_data

        def json(self):
            return self._json

    drug_html = (
        '<html><body><h1>Valtan-a 5 mg/160 mg 28 Film Tablet</h1>'
        '<p>Kırmızı reçete ile satılır. Soğuk zincir 2-8°C saklanmalıdır.</p>'
        '<script type="application/ld+json">'
        '{"@context":"https://schema.org","@graph":['
        '{"@type":"Substance","name":"Valtan-a 5 mg/160 mg 28 Film Tablet","manufacturer":{"name":"Demo İlaç A.Ş."}},'
        '{"@type":"BreadcrumbList","itemListElement":['
        '{"position":1,"name":"Ana sayfa"},{"position":2,"name":"Kalp Damar Sistemi"}]}'
        ']}</script></body></html>'
    )

    def fake_get(url, **kwargs):
        if "ilacprospektusu.com" in url and "8699525090010" in url:
            return FakeResp(200, url="https://www.ilacprospektusu.com/ilac/55/valtan-a", text=drug_html)
        if "openbeautyfacts.org" in url and "3337872411991" in url:
            return FakeResp(
                200,
                url=url,
                json_data={
                    "status": 1,
                    "product": {
                        "product_name_tr": "Effaclar Temizleme Jeli 400 ml",
                        "brands": "La Roche-Posay",
                        "categories": "Dermokozmetik, Yüz Temizleme",
                    },
                },
            )
        return FakeResp(404, url=url, text="", json_data={"status": 0})

    monkeypatch.setattr(requests, "get", fake_get)

    # 1) API üzerinden Türkiye ilacı arama ve kataloğa otomatik kaydetme
    res_drug = c.post(
        "/api/products/lookup-internet",
        headers=_auth(at),
        json={"barcode": "8699525090010", "save": True},
    )
    assert res_drug.status_code == 200
    dj = res_drug.get_json()
    assert dj["found"] is True and dj["saved"] is True
    assert dj["source"] == "ilacprospektusu"
    assert dj["product"]["key"] == "08699525090010"
    assert dj["product"]["name"] == "Valtan-a 5 mg/160 mg 28 Film Tablet"
    assert dj["product"]["kind"] == "ilac"
    assert dj["product"]["company"] == "Demo İlaç A.Ş."
    assert dj["product"]["grp"] == "Kalp Damar Sistemi"
    assert dj["product"]["reg_type"] == "kirmizi"
    assert dj["product"]["cold_chain"] is True

    # 2) Sayım sırasında katalogda olmayan dermokozmetik okutulunca arka planda otomatik bulup kaydetmeli
    monkeypatch.setattr(config, "AUTO_INTERNET_LOOKUP", True)
    bls.reset_lookup_cache()
    sess_res = c.post(
        "/api/sessions",
        headers=_auth(at),
        json={"name": "İnternet Lookup Oturumu", "pharmacy_id": env["pharmacy_id"]},
    )
    assert sess_res.status_code == 201
    sid = sess_res.get_json()["id"]
    sc = c.post(f"/api/sessions/{sid}/scan", headers=_auth(at), json={"raw": "3337872411991", "qty": 1})
    assert sc.status_code == 200 and sc.get_json()["ok"] is True

    # Arka plan iş parçacığının kataloğu güncellemesini bekle
    found_in_db = None
    for _ in range(40):
        with db.get_conn() as conn:
            row = conn.execute("SELECT * FROM products WHERE key = ?", ("03337872411991",)).fetchone()
            if row and row["name"]:
                found_in_db = dict(row)
                break
        time.sleep(0.05)

    assert found_in_db is not None
    assert found_in_db["name"] == "Effaclar Temizleme Jeli 400 ml"
    assert found_in_db["company"] == "La Roche-Posay"
    assert found_in_db["grp"] == "Dermokozmetik"
    assert found_in_db["kind"] == "urun"
