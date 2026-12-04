import io
import sqlite3

from openpyxl import Workbook, load_workbook

import config
import db
import gs1
from tests.api_helpers import _auth, _create_user_and_login, _make_gtin14


def test_pharmacies_crud_rbac_session_requirement_and_report_integration(env):

    c = env["client"]
    at = env["admin_token"]
    _, yt = _create_user_and_login(c, at, "yetkili1", "yetkili")
    _, st = _create_user_and_login(c, at, "sayimci1", "sayimci")

    # Sayımcı eczane uç noktalarına erişemez
    assert c.get("/api/pharmacies", headers=_auth(st)).status_code == 403
    assert c.post(
        "/api/pharmacies",
        headers=_auth(st),
        json={"name": "Deneme", "district": "Kadıköy", "pharmacist_name": "Ali Veli", "phone": "05320000000"},
    ).status_code == 403

    # Zorunlu alan ve GLN doğrulaması
    assert c.post(
        "/api/pharmacies",
        headers=_auth(yt),
        json={"name": "Eksik"},
    ).status_code == 400
    assert c.post(
        "/api/pharmacies",
        headers=_auth(yt),
        json={
            "name": "Hatalı GLN Eczanesi",
            "district": "Beşiktaş",
            "pharmacist_name": "Ecz. Selin Ak",
            "phone": "05329998877",
            "gln": "12345",
        },
    ).status_code == 400

    # Yetkili yeni eczane ekleyebilir ve düzenleyebilir
    p_res = c.post(
        "/api/pharmacies",
        headers=_auth(yt),
        json={
            "name": "Güneş Eczanesi",
            "district": "Kadıköy",
            "pharmacist_name": "Ecz. Zeynep Demir",
            "phone": "0533 444 55 66",
            "gln": "8680002000002",
            "address": "Bahariye Cad. No: 5",
        },
    )
    assert p_res.status_code == 201
    ph_id = p_res.get_json()["id"]

    # Aynı GLN ile mükerrer kayıt 409 dönmeli
    dup_gln = c.post(
        "/api/pharmacies",
        headers=_auth(at),
        json={
            "name": "Klon Eczane",
            "district": "Kadıköy",
            "pharmacist_name": "Ecz. Veli",
            "phone": "0533 000 11 22",
            "gln": "8680002000002",
        },
    )
    assert dup_gln.status_code == 409

    # Boş/kullanılmayan eczaneyi yetkili silemez (403), admin silebilir (200)
    tmp_ph = c.post(
        "/api/pharmacies",
        headers=_auth(at),
        json={
            "name": "Silinecek Eczane",
            "district": "Üsküdar",
            "pharmacist_name": "Ecz. Can",
            "phone": "0534 111 22 33",
        },
    ).get_json()["id"]
    assert c.delete(f"/api/pharmacies/{tmp_ph}", headers=_auth(yt)).status_code == 403
    assert c.delete(f"/api/pharmacies/{tmp_ph}", headers=_auth(at)).status_code == 200

    # Eczane seçilmeden oturum açılamaz
    assert c.post("/api/sessions", headers=_auth(at), json={"name": "Eczanesiz"}).status_code == 400

    # Pasif eczane ile oturum açılamaz
    assert c.patch(f"/api/pharmacies/{ph_id}", headers=_auth(yt), json={"active": False}).status_code == 200
    assert c.post(
        "/api/sessions",
        headers=_auth(at),
        json={"name": "Pasif Deneme", "pharmacy_id": ph_id},
    ).status_code == 404
    assert c.patch(f"/api/pharmacies/{ph_id}", headers=_auth(yt), json={"active": True}).status_code == 200

    # Stok yüklerken eczane bağlama ve filtreleme
    wb = Workbook()
    ws = wb.active
    ws.append(["Barkod", "Ürün Adı", "Stok"])
    ws.append(["ECZ-URUN-1", "ECZANE ÜRÜNÜ", 5])
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    prev = c.post(
        "/api/stock/preview",
        headers=_auth(at),
        data={"file": (buf, "ecz_stok.xlsx")},
        content_type="multipart/form-data",
    ).get_json()
    imp = c.post(
        "/api/stock/import",
        headers=_auth(at),
        json={
            "file_id": prev["file_id"],
            "mapping": prev["mapping"],
            "header_row": prev["header_row"],
            "name": "Güneş Stok",
            "pharmacy_id": ph_id,
        },
    ).get_json()
    assert imp["ok"] is True

    imp_list = c.get(f"/api/stock/imports?pharmacy_id={ph_id}", headers=_auth(yt)).get_json()["imports"]
    assert len(imp_list) == 1
    assert imp_list[0]["pharmacy_name"] == "Güneş Eczanesi"

    # Eczane seçilerek oturum açma ve okutma
    sid = c.post(
        "/api/sessions",
        headers=_auth(at),
        json={"name": "Güneş Sayım", "pharmacy_id": ph_id, "stock_import_id": imp["import_id"]},
    ).get_json()["id"]
    c.post(f"/api/sessions/{sid}/scan", headers=_auth(st), json={"raw": "ECZ-URUN-1", "qty": 5})

    # Bağlı eczane silinemez (409)
    assert c.delete(f"/api/pharmacies/{ph_id}", headers=_auth(at)).status_code == 409

    # /api/sessions?pharmacy_id= filtresi hem yetkili hem sayımcı için çalışmalı
    assert len(c.get(f"/api/sessions?pharmacy_id={ph_id}", headers=_auth(st)).get_json()["sessions"]) == 1
    assert len(c.get(f"/api/sessions?pharmacy_id={env['pharmacy_id']}", headers=_auth(st)).get_json()["sessions"]) == 0

    # Rapor, LOT/SKT, İlerleme ve Excel Özet sayfasında eczane bilgileri görünmeli
    rep = c.get(f"/api/sessions/{sid}/report", headers=_auth(yt)).get_json()
    assert rep["session"]["pharmacy"]["name"] == "Güneş Eczanesi"
    assert rep["session"]["pharmacy"]["district"] == "Kadıköy"
    assert rep["session"]["pharmacy"]["pharmacist_name"] == "Ecz. Zeynep Demir"
    assert rep["session"]["pharmacy"]["phone"] == "0533 444 55 66"
    assert rep["session"]["pharmacy"]["gln"] == "8680002000002"

    lots = c.get(f"/api/sessions/{sid}/report/lots", headers=_auth(yt)).get_json()
    assert lots["session"]["pharmacy"]["name"] == "Güneş Eczanesi"

    prog = c.get(f"/api/sessions/{sid}/progress", headers=_auth(yt)).get_json()
    assert prog["session"]["pharmacy"]["name"] == "Güneş Eczanesi"

    xlsx = c.get(f"/api/sessions/{sid}/report/export", headers=_auth(yt))
    assert xlsx.status_code == 200
    ewb = load_workbook(io.BytesIO(xlsx.data))
    ozet_rows = {ewb["Özet"].cell(r, 1).value: ewb["Özet"].cell(r, 2).value for r in range(1, 20)}
    assert ozet_rows.get("Eczane Adı") == "Güneş Eczanesi"
    assert ozet_rows.get("Semt") == "Kadıköy"
    assert ozet_rows.get("Eczacı Adı Soyadı") == "Ecz. Zeynep Demir"
    assert ozet_rows.get("Telefon") == "0533 444 55 66"
    assert ozet_rows.get("GLN No") == "8680002000002"

    # Eczanesiz eski oturuma okutma engellenmeli ve sayımcı listesinde görünmemeli
    with db.get_conn() as conn:
        leg_cur = conn.execute(
            "INSERT INTO count_sessions(name, status, pharmacy_id, created_by) VALUES (?,?,NULL,1)",
            ("Eczanesiz Eski Oturum", "acik"),
        )
        legacy_sid = leg_cur.lastrowid

    assert c.post(
        f"/api/sessions/{legacy_sid}/scan",
        headers=_auth(at),
        json={"raw": "LEGACY-1", "qty": 1},
    ).status_code == 409
    assert c.post(
        f"/api/sessions/{legacy_sid}/scan-batch",
        headers=_auth(at),
        json={"items": [{"client_uuid": "leg-1", "raw": "LEGACY-1", "qty": 1}]},
    ).status_code == 409
    sayimci_sids = [s["id"] for s in c.get("/api/sessions", headers=_auth(st)).get_json()["sessions"]]
    assert legacy_sid not in sayimci_sids
    admin_sids = [s["id"] for s in c.get("/api/sessions", headers=_auth(at)).get_json()["sessions"]]
    assert legacy_sid in admin_sids

    # Admin eski oturuma eczane bağladıktan sonra okutma yapılabilmeli
    assert c.patch(
        f"/api/sessions/{legacy_sid}",
        headers=_auth(at),
        json={"pharmacy_id": ph_id},
    ).status_code == 200
    assert c.post(
        f"/api/sessions/{legacy_sid}/scan",
        headers=_auth(st),
        json={"raw": "LEGACY-OK", "qty": 1},
    ).get_json()["status"] == "saved"

    # Eski veritabanı migrasyonu: pharmacies ve pharmacy_id sütunları yokken init_db güvenle yükseltmeli
    legacy_db = env["tmp_path"] / "legacy.db"
    lconn = sqlite3.connect(str(legacy_db))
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
        CREATE TABLE stock_imports (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            source_file TEXT,
            created_by INTEGER,
            created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
        );
        CREATE TABLE count_sessions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'acik',
            stock_import_id INTEGER,
            note TEXT,
            created_by INTEGER,
            created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
            closed_at TEXT
        );
        """
    )
    lconn.commit()
    lconn.close()

    old_path = config.DB_PATH
    config.DB_PATH = str(legacy_db)
    try:
        db.init_db()
        with db.get_conn() as conn:
            sess_cols = {r[1] for r in conn.execute("PRAGMA table_info(count_sessions)").fetchall()}
            imp_cols = {r[1] for r in conn.execute("PRAGMA table_info(stock_imports)").fetchall()}
            assert "pharmacy_id" in sess_cols
            assert "pharmacy_id" in imp_cols
            assert conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='pharmacies'"
            ).fetchone()
    finally:
        config.DB_PATH = old_path


def test_session_zones_workflow_live_filter_and_rbac(env):
    c = env["client"]
    at = env["admin_token"]
    sf_id, sf_tok = _create_user_and_login(c, at, "zone_free", "sayimci")
    sl_id, sl_tok = _create_user_and_login(c, at, "zone_locked", "sayimci")

    s_res = c.post(
        "/api/sessions",
        headers=_auth(at),
        json={
            "name": "Raf Planlı Sayım",
            "pharmacy_id": env["pharmacy_id"],
            "zones": ["Soğuk Zincir", "Reçeteli Raf 1"],
            "users": [{"id": sf_id, "area": ""}, {"id": sl_id, "area": "Reçeteli Raf 1"}],
        },
    )
    assert s_res.status_code == 201
    sid = s_res.get_json()["id"]

    sess = c.get(f"/api/sessions/{sid}", headers=_auth(at)).get_json()["session"]
    zmap = {z["name"]: z for z in sess["zones"]}
    assert zmap["Soğuk Zincir"]["status"] == "bekliyor"
    assert zmap["Reçeteli Raf 1"]["status"] == "bekliyor"

    # Okutma yapılınca bekliyor -> sayiliyor geçişi ve sayaç artışı
    assert c.post(
        f"/api/sessions/{sid}/scan",
        headers=_auth(sf_tok),
        json={"raw": "URUN-Z1", "qty": 2, "area": "Soğuk Zincir"},
    ).get_json()["status"] == "saved"
    assert c.post(
        f"/api/sessions/{sid}/scan",
        headers=_auth(sl_tok),
        json={"raw": "URUN-Z2", "qty": 3, "area": "YanlışRaf"},  # atamalı kullanıcı Reçeteli Raf 1'e yazılır
    ).get_json()["status"] == "saved"

    zones = c.get(f"/api/sessions/{sid}/zones", headers=_auth(sf_tok)).get_json()["zones"]
    zmap = {z["name"]: z for z in zones}
    assert zmap["Soğuk Zincir"]["status"] == "sayiliyor"
    assert zmap["Soğuk Zincir"]["scans"] == 1
    assert zmap["Soğuk Zincir"]["units"] == 2
    assert zmap["Reçeteli Raf 1"]["status"] == "sayiliyor"
    assert zmap["Reçeteli Raf 1"]["units"] == 3

    # Canlı takip area filtresi
    area_items = c.get(f"/api/sessions/{sid}/items?area=So%C4%9Fuk%20Zincir", headers=_auth(at)).get_json()
    assert area_items["total"] == 1
    assert area_items["items"][0]["key"] == "URUN-Z1"

    # Sayımcı raf tamamlama & atanmış sayımcı diğer rafı değiştiremez
    zid_cold = zmap["Soğuk Zincir"]["id"]
    zid_rx1 = zmap["Reçeteli Raf 1"]["id"]

    assert c.patch(
        f"/api/sessions/{sid}/zones/{zid_cold}",
        headers=_auth(sl_tok),
        json={"status": "tamamlandi"},
    ).status_code == 403

    ok_done = c.patch(
        f"/api/sessions/{sid}/zones/{zid_cold}",
        headers=_auth(sf_tok),
        json={"status": "tamamlandi"},
    )
    assert ok_done.status_code == 200
    assert ok_done.get_json()["zone"]["completed_by"] == sf_id
    assert ok_done.get_json()["zone"]["completed_at"]

    assert c.patch(
        f"/api/sessions/{sid}/zones/{zid_rx1}",
        headers=_auth(sl_tok),
        json={"status": "tamamlandi"},
    ).status_code == 200

    prog = c.get(f"/api/sessions/{sid}/progress", headers=_auth(at)).get_json()
    assert prog["zones_total"] == 2
    assert prog["zones_completed"] == 2

    # Sayımcı raf ekleyip silemez; Admin ekleyip silebilir
    assert c.post(f"/api/sessions/{sid}/zones", headers=_auth(sf_tok), json={"name": "Depo"}).status_code == 403
    add_depo = c.post(f"/api/sessions/{sid}/zones", headers=_auth(at), json={"name": "Depo"})
    assert add_depo.status_code == 201
    zid_depo = next(z["id"] for z in add_depo.get_json()["zones"] if z["name"] == "Depo")
    assert c.post(f"/api/sessions/{sid}/zones", headers=_auth(at), json={"name": "Depo"}).status_code == 409
    assert c.delete(f"/api/sessions/{sid}/zones/{zid_depo}", headers=_auth(sf_tok)).status_code == 403
    assert c.delete(f"/api/sessions/{sid}/zones/{zid_depo}", headers=_auth(at)).status_code == 200

    # Kapalı oturumda raf değiştirilemez
    assert c.patch(f"/api/sessions/{sid}", headers=_auth(at), json={"status": "kapali"}).status_code == 200
    assert c.patch(
        f"/api/sessions/{sid}/zones/{zid_cold}",
        headers=_auth(at),
        json={"status": "sayiliyor"},
    ).status_code == 409
    assert c.post(f"/api/sessions/{sid}/zones", headers=_auth(at), json={"name": "Yeni"}).status_code == 409
    assert c.delete(f"/api/sessions/{sid}/zones/{zid_cold}", headers=_auth(at)).status_code == 409


def test_post_scan_stock_link_product_detail_recount_merge_manual_and_its_reconcile(env):
    c = env["client"]
    at = env["admin_token"]
    _, yt = _create_user_and_login(c, at, "saha_yetkili", "yetkili")
    s1_id, s1_tok = _create_user_and_login(c, at, "saha_sayimci1", "sayimci")
    s2_id, s2_tok = _create_user_and_login(c, at, "saha_sayimci2", "sayimci")

    g_drug = _make_gtin14("0869954602011")
    g_syrup = _make_gtin14("0869954602022")
    g_otc = _make_gtin14("0869954602033")

    for bc, nm, kd in [
        (g_drug, "PAROL 500 MG TABLET", "ilac"),
        (g_syrup, "ÖKSÜRÜK ŞURUP 150 ML", "ilac"),
        (g_otc, "VİTAMİN C EFERvesan", "urun"),
    ]:
        assert c.post("/api/products", headers=_auth(at), json={"barcode": bc, "name": nm, "kind": kd}).status_code == 201

    # 1) Önce stoksuz oturum aç ve 2 farklı sayımcıyla okutma yap
    sid_main = c.post(
        "/api/sessions",
        headers=_auth(at),
        json={
            "name": "Merkez Kat Sayımı",
            "pharmacy_id": env["pharmacy_id"],
            "zones": ["Ön Raf", "Kasa Arkası"],
            "users": [{"id": s1_id, "area": "Ön Raf"}, {"id": s2_id, "area": "Kasa Arkası"}],
        },
    ).get_json()["id"]

    dm_main_1 = f"01{g_drug}21SNMAIN01{gs1.GS}1729123110LOTM1"
    dm_main_2 = f"01{g_drug}21SNMAIN02{gs1.GS}1729123110LOTM1"
    assert c.post(f"/api/sessions/{sid_main}/scan", headers=_auth(s1_tok), json={"raw": dm_main_1}).get_json()["ok"] is True
    assert c.post(f"/api/sessions/{sid_main}/scan", headers=_auth(s2_tok), json={"raw": dm_main_2}).get_json()["ok"] is True
    assert c.post(f"/api/sessions/{sid_main}/scan", headers=_auth(s1_tok), json={"raw": g_otc, "qty": 3}).get_json()["ok"] is True
    assert c.post(f"/api/sessions/{sid_main}/scan", headers=_auth(s2_tok), json={"raw": g_otc, "qty": 4}).get_json()["ok"] is True

    # 6) İsimden Türkçe arama + karekodu yırtık ilaç için manuel ekleme
    srch = c.get(f"/api/sessions/{sid_main}/catalog-search?q=surup", headers=_auth(s1_tok)).get_json()
    assert srch["ok"] is True
    assert any(it["key"] == g_syrup for it in srch["items"])
    srch_tr = c.get(f"/api/sessions/{sid_main}/catalog-search?q=%C5%9Furup", headers=_auth(s1_tok)).get_json()
    assert any(it["key"] == g_syrup for it in srch_tr["items"])

    # Karekodu silinmiş 2 kutu şurup (serisiz ama SKT+LOT bilgili)
    man_no_sn = c.post(
        f"/api/sessions/{sid_main}/manual-add",
        headers=_auth(s1_tok),
        json={"key": g_syrup, "qty": 2, "lot": "LOTSYR1", "expiry": "2028-06-30"},
    ).get_json()
    assert man_no_sn["ok"] is True
    assert man_no_sn["item"]["qty"] == 2
    assert man_no_sn["item"]["expiry"] == "2028-06-30"

    # Kutuda seri numarası okunabiliyorsa adet otomatik 1 ve mükerrer seri korumalı
    man_sn = c.post(
        f"/api/sessions/{sid_main}/manual-add",
        headers=_auth(s1_tok),
        json={"key": g_syrup, "qty": 5, "serial": "SNSYR99", "lot": "LOTSYR1", "expiry": "2028-06-30"},
    ).get_json()
    assert man_sn["ok"] is True
    assert man_sn["item"]["qty"] == 1
    assert man_sn["item"]["serial"] == "SNSYR99"

    man_sn_dup = c.post(
        f"/api/sessions/{sid_main}/manual-add",
        headers=_auth(s2_tok),
        json={"key": g_syrup, "qty": 1, "serial": "SNSYR99"},
    ).get_json()
    assert man_sn_dup["ok"] is False
    assert man_sn_dup["status"] == "duplicate"

    # 4) Ayrı açılmış ikinci oturumu (Arka Depo) ana oturumla birleştirme
    sid_depo = c.post(
        "/api/sessions",
        headers=_auth(at),
        json={
            "name": "Arka Depo Sayımı",
            "pharmacy_id": env["pharmacy_id"],
            "zones": ["Arka Depo"],
        },
    ).get_json()["id"]
    dm_depo_new = f"01{g_drug}21SNDEPO03{gs1.GS}1729123110LOTM1"
    assert c.post(
        f"/api/sessions/{sid_depo}/scan",
        headers=_auth(s2_tok),
        json={"raw": dm_main_1, "area": "Arka Depo"},  # ana oturumda da var -> birleştirmede mükerrer atlanmalı!
    ).get_json()["ok"] is True
    assert c.post(
        f"/api/sessions/{sid_depo}/scan",
        headers=_auth(s2_tok),
        json={"raw": dm_depo_new, "area": "Arka Depo"},
    ).get_json()["ok"] is True
    assert c.post(
        f"/api/sessions/{sid_depo}/scan",
        headers=_auth(s2_tok),
        json={"raw": g_otc, "qty": 5, "area": "Arka Depo"},
    ).get_json()["ok"] is True

    # Farklı eczane oturumu birleştirilememeli (409)
    ph2 = c.post(
        "/api/pharmacies",
        headers=_auth(at),
        json={"name": "Başka Eczane", "district": "Çankaya", "pharmacist_name": "Ecz. Ali", "phone": "05320009988"},
    ).get_json()["id"]
    sid_other_ph = c.post("/api/sessions", headers=_auth(at), json={"name": "Diğer", "pharmacy_id": ph2}).get_json()["id"]
    assert c.post(
        f"/api/sessions/{sid_main}/merge",
        headers=_auth(yt),
        json={"source_session_ids": [sid_other_ph]},
    ).status_code == 409

    # Önizleme (dry_run=True) ve gerçek birleştirme
    m_dry = c.post(
        f"/api/sessions/{sid_main}/merge",
        headers=_auth(yt),
        json={"source_session_ids": [sid_depo], "dry_run": True},
    ).get_json()
    assert m_dry["ok"] is True
    assert m_dry["merged_scans"] == 2
    assert m_dry["merged_units"] == 6
    assert m_dry["duplicate_serials_skipped"] == 1

    m_commit = c.post(
        f"/api/sessions/{sid_main}/merge",
        headers=_auth(yt),
        json={"source_session_ids": [sid_depo], "close_sources": True},
    ).get_json()
    assert m_commit["ok"] is True
    assert m_commit["merged_units"] == 6
    assert c.get(f"/api/sessions/{sid_depo}", headers=_auth(at)).get_json()["session"]["status"] == "kapali"

    # 1b) Sayımdan SONRA stok yükleyip mevcut oturuma bağlama!
    wb = Workbook()
    ws = wb.active
    ws.append(["Barkod", "Ürün Adı", "Stok"])
    ws.append([g_drug, "PAROL 500 MG TABLET", 3])       # sayılan 3 -> eşit
    ws.append([g_syrup, "ÖKSÜRÜK ŞURUP 150 ML", 5])     # sayılan 3 (2+1) -> -2 eksik
    ws.append([g_otc, "VİTAMİN C EFERVESAN", 10])       # sayılan 12 (3+4+5) -> +2 fazla
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    prev = c.post(
        "/api/stock/preview",
        headers=_auth(yt),
        data={"file": (buf, "sonradan_stok.xlsx")},
        content_type="multipart/form-data",
    ).get_json()
    imp_id = c.post(
        "/api/stock/import",
        headers=_auth(yt),
        json={
            "file_id": prev["file_id"],
            "mapping": prev["mapping"],
            "header_row": prev["header_row"],
            "name": "Sayım Sonrası Stok",
            "pharmacy_id": env["pharmacy_id"],
        },
    ).get_json()["import_id"]

    link_res = c.patch(
        f"/api/sessions/{sid_main}",
        headers=_auth(yt),
        json={"stock_import_id": imp_id},
    )
    assert link_res.status_code == 200

    rep = c.get(f"/api/sessions/{sid_main}/report", headers=_auth(yt)).get_json()
    assert rep["session"]["has_stock"] is True
    assert rep["session"]["stock_import_id"] == imp_id
    by_k = {r["key"]: r for r in rep["rows"]}
    assert by_k[g_drug]["status"] == "esit" and by_k[g_drug]["counted"] == 3
    assert by_k[g_syrup]["status"] == "eksik" and by_k[g_syrup]["diff"] == -2
    assert by_k[g_otc]["status"] == "fazla" and by_k[g_otc]["diff"] == 2

    # 2) Ürün bazlı "Kim, Hangi Rafta Okuttu?" detayı
    assert c.get(f"/api/sessions/{sid_main}/report/product/{g_otc}", headers=_auth(s1_tok)).status_code == 403
    det = c.get(f"/api/sessions/{sid_main}/report/product/{g_otc}", headers=_auth(yt)).get_json()
    assert det["ok"] is True
    assert det["product"]["counted"] == 12
    assert len(det["by_user_area"]) == 3  # Ön Raf (3), Kasa Arkası (4), Arka Depo (5)
    assert {g["area"] for g in det["by_user_area"]} == {"Ön Raf", "Kasa Arkası", "Arka Depo"}

    # 3) Farklı çıkanları yeniden sayım (kontrol listesi) moduna gönderme ve sayımcı onayı
    rc_create = c.post(
        f"/api/sessions/{sid_main}/recount-tasks",
        headers=_auth(yt),
        json={"statuses": ["eksik", "fazla"], "note": "Rafları tekrar sayın"},
    )
    assert rc_create.status_code == 201
    rc_data = rc_create.get_json()
    assert rc_data["summary"]["pending"] == 2

    # Sayımcı listeyi görür ancak SHOW_STOCK_TO_COUNTER=False iken expected_stock gizlidir
    rc_counter = c.get(f"/api/sessions/{sid_main}/recount-tasks", headers=_auth(s1_tok)).get_json()
    assert rc_counter["summary"]["pending"] == 2
    t_otc = next(t for t in rc_counter["tasks"] if t["key"] == g_otc)
    assert "expected_stock" not in t_otc
    assert "Arka Depo (5)" in t_otc["hint_areas"]

    rc_upd = c.patch(
        f"/api/sessions/{sid_main}/recount-tasks/{t_otc['id']}",
        headers=_auth(s1_tok),
        json={"status": "kontrol_edildi", "checked_qty": 12, "checked_note": "3 rafta toplam 12 doğrulandı"},
    ).get_json()
    assert rc_upd["summary"]["checked"] == 1
    assert rc_upd["summary"]["pending"] == 1

    rc_del = c.delete(f"/api/sessions/{sid_main}/recount-tasks?only_checked=1", headers=_auth(yt)).get_json()
    assert rc_del["deleted"] == 1
    assert rc_del["summary"]["total"] == 1

    # 5) İTS Sahiplik / Karekod Mutabakatı (Rafta Var - İTS'de Yok & İTS'de Var - Rafta Yok)
    # Oturumdaki seriler: (g_drug, SNMAIN01), (g_drug, SNMAIN02), (g_drug, SNDEPO03), (g_syrup, SNSYR99) -> 4 karekod
    # İTS listesinde: SNMAIN01 + SNMAIN02 (eşleşen=2) + SNITSONLY1 (İTS'de var rafta yok=1); SNDEPO03 ve SNSYR99 İTS'de yok (=2)
    its_csv = (
        "GTIN;SeriNo;LOT;SKT\n"
        f"{g_drug};SNMAIN01;LOTM1;2029-12-31\n"
        f"{g_drug};SNMAIN02;LOTM1;2029-12-31\n"
        f"{g_drug};SNITSONLY1;LOTM9;2029-12-31\n"
    ).encode()

    assert c.post(
        f"/api/its/reconcile/{sid_main}",
        headers=_auth(s1_tok),
        data={"file": (io.BytesIO(its_csv), "its_stok.csv")},
        content_type="multipart/form-data",
    ).status_code == 403

    rec = c.post(
        f"/api/its/reconcile/{sid_main}",
        headers=_auth(yt),
        data={"file": (io.BytesIO(its_csv), "its_stok.csv")},
        content_type="multipart/form-data",
    ).get_json()
    assert rec["ok"] is True
    assert rec["summary"]["counted_total"] == 4
    assert rec["summary"]["its_total"] == 3
    assert rec["summary"]["matched_count"] == 2
    assert rec["summary"]["only_counted_count"] == 2
    assert rec["summary"]["only_its_count"] == 1
    assert {x["sn"] for x in rec["only_counted"]} == {"SNDEPO03", "SNSYR99"}
    assert [x["sn"] for x in rec["only_its"]] == ["SNITSONLY1"]
