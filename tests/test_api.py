import io
import os
import sqlite3
import sys
from pathlib import Path

import pytest
from openpyxl import Workbook, load_workbook

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import app as flask_app  # noqa: E402
import config  # noqa: E402
import db  # noqa: E402
import gs1  # noqa: E402


def _make_gtin14(body13="0869954601001"):
    return body13 + str(gs1.check_digit(body13))


def _auth(token):
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture()
def env(tmp_path, monkeypatch, capsys):
    db_path = tmp_path / "test_sayim.db"
    up_dir = tmp_path / "uploads"
    bk_dir = tmp_path / "backups"
    cfg_path = tmp_path / "test_config.ini"
    monkeypatch.setattr(config, "DB_PATH", str(db_path))
    monkeypatch.setattr(config, "UPLOAD_DIR", str(up_dir))
    monkeypatch.setattr(config, "BACKUP_DIR", str(bk_dir))
    monkeypatch.setattr(config, "CONFIG_FILE", str(cfg_path))
    monkeypatch.setattr(config, "SHOW_STOCK_TO_COUNTER", False)
    monkeypatch.setattr(config, "REQUIRE_DATAMATRIX_FOR_DRUGS", True)
    monkeypatch.setattr(config, "AUTO_INTERNET_LOOKUP", False)
    from services.barcode_lookup_service import reset_lookup_cache
    reset_lookup_cache()
    monkeypatch.setattr(config, "EXPIRED_POLICY", "uyar")
    monkeypatch.setattr(config, "EXPIRY_WARN_DAYS", 90)
    monkeypatch.setattr(config, "MAX_QTY_PER_SCAN", 999)
    monkeypatch.setattr(config, "UNDO_WINDOW_MINUTES", 30)
    monkeypatch.setattr(config, "DIFF_TOLERANCE_QTY", 0)
    monkeypatch.setattr(config, "DIFF_TOLERANCE_PCT", 0.0)
    monkeypatch.setattr(config, "STOCK_DUP_POLICY", "topla")
    monkeypatch.setattr(config, "ALLOW_NEGATIVE_STOCK", False)
    monkeypatch.setattr(config, "BACKUP_KEEP", 3)
    monkeypatch.setattr(config, "AUTO_BACKUP_HOURS", 0)
    monkeypatch.setattr(config, "AUTO_BACKUP_MODE", "interval")
    monkeypatch.setattr(config, "BACKUP_SYNC_DIR", "")
    monkeypatch.setattr(config, "BACKUP_SYNC_KEEP", 14)
    monkeypatch.setattr(config, "EXPORT_DETAIL_SHEET", True)
    flask_app.reset_login_rate_limiter()

    db.init_db()
    out = capsys.readouterr().out
    admin_pwd = ""
    for line in out.splitlines():
        if "Şifre" in line and ":" in line:
            admin_pwd = line.split(":", 1)[1].strip()
            break

    flask_app.app.config["TESTING"] = True
    client = flask_app.app.test_client()

    r = client.post("/api/login", json={"username": "admin", "password": admin_pwd}).get_json()
    assert r["ok"] is True
    assert r["user"]["must_change_password"] is True

    # Zorunlu şifre değişimi öncesi blok kontrolü
    blocked = client.get("/api/users", headers=_auth(r["token"]))
    assert blocked.status_code == 403

    ch = client.post(
        "/api/me/password",
        headers=_auth(r["token"]),
        json={"old_password": admin_pwd, "new_password": "AdminTest123"},
    ).get_json()
    assert ch["ok"] is True

    ph = client.post(
        "/api/pharmacies",
        headers=_auth(r["token"]),
        json={
            "name": "Merkez Test Eczanesi",
            "district": "Çankaya",
            "pharmacist_name": "Ecz. Mehmet Kaya",
            "phone": "0532 111 22 33",
            "gln": "8680001000001",
            "address": "Atatürk Bulvarı No: 10",
        },
    )
    assert ph.status_code == 201

    return {
        "client": client,
        "admin_token": r["token"],
        "pharmacy_id": ph.get_json()["id"],
        "tmp_path": tmp_path,
        "initial_admin_pwd": admin_pwd,
    }


def _create_user_and_login(client, admin_token, username, role, new_pw="Pass12345"):
    c = client.post(
        "/api/users",
        headers=_auth(admin_token),
        json={"username": username, "full_name": username.title(), "role": role},
    ).get_json()
    assert c["ok"] is True
    l1 = client.post("/api/login", json={"username": username, "password": c["temp_password"]}).get_json()
    assert l1["ok"] is True
    ch = client.post(
        "/api/me/password",
        headers=_auth(l1["token"]),
        json={"old_password": c["temp_password"], "new_password": new_pw},
    ).get_json()
    assert ch["ok"] is True
    l2 = client.post("/api/login", json={"username": username, "password": new_pw}).get_json()
    assert l2["ok"] is True
    return c["id"], l2["token"]


# ------------------------------------------------------------------ 1. GS1
def test_gs1_parsing_and_calendar_validation():
    g = _make_gtin14()
    r_gs = gs1.parse_scan(f"01{g}21SER001{gs1.GS}17280200" + "10LOT1")
    assert r_gs.ok is True
    assert r_gs.kind == "ilac"
    assert r_gs.key == g
    assert r_gs.serial == "SER001"
    assert r_gs.lot == "LOT1"
    assert r_gs.expiry == "2028-02-29"  # 2028 artık yıl son günü

    r_nogs = gs1.parse_scan(f"01{g}21SER00217281231" + "10LOT2")
    assert r_nogs.ok is True
    assert r_nogs.serial == "SER002"
    assert r_nogs.expiry == "2028-12-31"
    assert r_nogs.warnings

    # 31 Şubat geçersiz takvim tarihi -> GS1 olarak ayrıştırılmamalı
    r_bad_date = gs1.parse_scan(f"01{g}21SER003{gs1.GS}17270231")
    assert r_bad_date.expiry is None
    assert r_bad_date.serial is None

    # EAN-13 -> GTIN-14
    ean13 = "869954601001" + str(gs1.check_digit("869954601001"))
    r_ean = gs1.parse_scan(ean13)
    assert r_ean.ok is True
    assert r_ean.kind == "urun"
    assert r_ean.key == "0" + ean13

    # Backtracking bütçe koruması (uzun bozuk veri hızlı reddedilmeli)
    noisy = f"01{g}10" + ("A" * 18) + "21" + ("B" * 18) + "99INVALID"
    r_noisy = gs1.parse_scan(noisy)
    assert r_noisy.key != g or not r_noisy.serial


def test_gs1_nogs_user_datamatrix_and_edge_cases(env):
    g = _make_gtin14()
    dm_user_1 = "01086826151841332125760000227611172807311026369"
    dm_user_2 = "01086826151841332125760000227599172807311026369"

    r1 = gs1.parse_scan(dm_user_1)
    assert r1.ok is True
    assert r1.kind == "ilac"
    assert r1.key == "08682615184133"
    assert r1.serial == "25760000227611"
    assert r1.expiry == "2028-07-31"
    assert r1.lot == "26369"
    assert r1.warnings

    r2 = gs1.parse_scan(dm_user_2)
    assert r2.ok is True
    assert r2.kind == "ilac"
    assert r2.key == "08682615184133"
    assert r2.serial == "25760000227599"
    assert r2.expiry == "2028-07-31"
    assert r2.lot == "26369"
    assert r2.warnings

    # Seri içinde GS1 olmayan AI rakamları (20, 22, 30, 37, 240) veya iç içe 17+tarih+10
    for serial in ("20112230372409", "991725011055"):
        r_emb = gs1.parse_scan(f"01{g}21{serial}172807311026369")
        assert r_emb.ok is True
        assert r_emb.serial == serial
        assert r_emb.expiry == "2028-07-31"
        assert r_emb.lot == "26369"

    # GS'li dizede son değişken alan (10 veya 21) içinde '22' geçerse kesilmemeli
    r_gs_tail_lot = gs1.parse_scan(f"01{g}21SER001{gs1.GS}17280731102622369")
    assert r_gs_tail_lot.serial == "SER001"
    assert r_gs_tail_lot.lot == "2622369"
    r_gs_tail_sn = gs1.parse_scan(f"01{g}1728073110LOT1{gs1.GS}2125760000227611")
    assert r_gs_tail_sn.lot == "LOT1"
    assert r_gs_tail_sn.serial == "25760000227611"

    # Alternatif GS'siz ilaç AI sıraları
    sn14 = "25760000227611"
    alt_orders = [
        f"01{g}17280731102636921{sn14}",
        f"01{g}1728073121{sn14}1026369",
        f"01{g}10263691728073121{sn14}",
        f"01{g}21{sn14}102636917280731",
    ]
    for code in alt_orders:
        r_alt = gs1.parse_scan(code)
        assert r_alt.ok is True
        assert r_alt.serial == sn14
        assert r_alt.lot == "26369"
        assert r_alt.expiry == "2028-07-31"

    # 3-AI (LOT yok): seri içinde '10' olsa bile bölünmemeli
    r_3ai = gs1.parse_scan(f"01{g}212576100022761117280731")
    assert r_3ai.serial == "25761000227611"
    assert r_3ai.expiry == "2028-07-31"
    assert r_3ai.lot is None

    # 5-AI (AI 11 üretim tarihi ile genel GS1 yedeği)
    r_5ai = gs1.parse_scan(f"01{g}1125010117280731102636921{sn14}")
    assert r_5ai.ok is True
    assert r_5ai.serial == sn14
    assert r_5ai.lot == "26369"
    assert r_5ai.expiry == "2028-07-31"

    # Canlı oturumda her iki kullanıcı karekodunun art arda kaydedilip mükerrer sayılmaması
    c = env["client"]
    at = env["admin_token"]
    sess_res = c.post(
        "/api/sessions",
        headers=_auth(at),
        json={"name": "GS1 Seri Test Oturumu", "pharmacy_id": env["pharmacy_id"]},
    )
    assert sess_res.status_code == 201
    sid = sess_res.get_json()["id"]

    s1 = c.post(f"/api/sessions/{sid}/scan", headers=_auth(at), json={"raw": dm_user_1}).get_json()
    assert s1["ok"] is True
    assert s1["status"] == "saved"
    assert s1["item"]["serial"] == "25760000227611"
    assert s1["item"]["lot"] == "26369"
    assert s1["item"]["expiry"] == "2028-07-31"

    s2 = c.post(f"/api/sessions/{sid}/scan", headers=_auth(at), json={"raw": dm_user_2}).get_json()
    assert s2["ok"] is True
    assert s2["status"] == "saved"
    assert s2["item"]["serial"] == "25760000227599"
    assert s2["item"]["lot"] == "26369"
    assert s2["item"]["expiry"] == "2028-07-31"

    dup = c.post(f"/api/sessions/{sid}/scan", headers=_auth(at), json={"raw": dm_user_1}).get_json()
    assert dup["ok"] is False
    assert dup["status"] == "duplicate"
    assert dup["serial"] == "25760000227611"


# ------------------------------------------------------------------ 2. Auth & Kullanıcılar
def test_auth_lock_roles_and_last_admin_guard(env):
    c = env["client"]
    at = env["admin_token"]

    # Son admin kapatılamaz
    res_self = c.patch("/api/users/1", headers=_auth(at), json={"active": False})
    assert res_self.status_code == 400

    # Yetkili ve sayımcı oluştur
    _, yt = _create_user_and_login(c, at, "yetkili1", "yetkili")
    sid_user, st = _create_user_and_login(c, at, "sayimci1", "sayimci")

    # Yetkili kullanıcı listesini görebilir, sayımcı göremez
    u_y = c.get("/api/users", headers=_auth(yt))
    assert u_y.status_code == 200
    assert len(u_y.get_json()["users"]) == 3
    assert c.get("/api/users", headers=_auth(st)).status_code == 403

    # Yanlış şifre ile kilitlenme ve kilit açıldıktan sonra temiz user nesnesi
    for _ in range(config.MAX_FAILED_LOGINS):
        bad = c.post("/api/login", json={"username": "sayimci1", "password": "wrong"})
        assert bad.status_code == 401

    locked = c.post("/api/login", json={"username": "sayimci1", "password": "Pass12345"})
    assert locked.status_code == 423

    # Kilit süresini geçmişe çek ve girişte locked_until=None döndüğünü doğrula
    with db.get_conn() as conn:
        conn.execute("UPDATE users SET locked_until='2000-01-01 00:00:00' WHERE id=?", (sid_user,))
    ok_login = c.post("/api/login", json={"username": "sayimci1", "password": "Pass12345"}).get_json()
    assert ok_login["ok"] is True
    assert ok_login["user"]["locked_until"] is None


# ------------------------------------------------------------------ 3. Stok İçe Aktarma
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


# ------------------------------------------------------------------ 4 & 5. Oturum & Sayım
def test_sessions_visibility_scanning_client_uuid_and_batch(env, monkeypatch):
    c = env["client"]
    at = env["admin_token"]
    _, yt = _create_user_and_login(c, at, "yetkili1", "yetkili")
    s1_id, s1_tok = _create_user_and_login(c, at, "sayimci1", "sayimci")
    _, s2_tok = _create_user_and_login(c, at, "sayimci2", "sayimci")

    sess1 = c.post(
        "/api/sessions",
        headers=_auth(at),
        json={"name": "Oturum 1", "pharmacy_id": env["pharmacy_id"], "users": [{"id": s1_id, "area": "A-1"}]},
    ).get_json()["id"]
    sess2 = c.post(
        "/api/sessions",
        headers=_auth(at),
        json={"name": "Oturum 2", "pharmacy_id": env["pharmacy_id"]},
    ).get_json()["id"]

    # sayimci2 yalnızca sess2'yi görebilir
    assert c.get(f"/api/sessions/{sess1}", headers=_auth(s2_tok)).status_code == 404
    assert c.get(f"/api/sessions/{sess2}", headers=_auth(s2_tok)).status_code == 200

    # Aynı client_uuid farklı oturumlarda çakışmamalı
    g_prod = _make_gtin14("0869954601002")
    r1 = c.post(
        f"/api/sessions/{sess1}/scan",
        headers=_auth(s1_tok),
        json={"raw": g_prod, "qty": 2, "client_uuid": "same-uuid-1"},
    ).get_json()
    assert r1["status"] == "saved"

    r2 = c.post(
        f"/api/sessions/{sess2}/scan",
        headers=_auth(s2_tok),
        json={"raw": g_prod, "qty": 3, "client_uuid": "same-uuid-1"},
    ).get_json()
    assert r2["status"] == "saved"
    assert r2["item"]["qty"] == 3

    # Aynı oturumda aynı client_uuid idempotent olmalı
    r1_again = c.post(
        f"/api/sessions/{sess1}/scan",
        headers=_auth(s1_tok),
        json={"raw": g_prod, "qty": 99, "client_uuid": "same-uuid-1"},
    ).get_json()
    assert r1_again["status"] == "synced_before"
    assert r1_again["item"]["qty"] == 2

    # scan-batch öğe bazlı area desteği (atanmış area yoksa öğeden alır)
    batch = c.post(
        f"/api/sessions/{sess2}/scan-batch",
        headers=_auth(s2_tok),
        json={"items": [
            {"client_uuid": "b-1", "raw": "RAF-KOD-1", "qty": 4, "area": "Depo-2"},
            {"client_uuid": "b-1", "raw": "RAF-KOD-1", "qty": 4, "area": "Depo-2"},
        ]},
    ).get_json()
    assert batch["saved"] == 2
    assert [x["status"] for x in batch["results"]] == ["saved", "synced_before"]
    with db.get_conn() as conn:
        row = conn.execute("SELECT area FROM count_items WHERE session_id=? AND client_uuid='b-1'",
                           (sess2,)).fetchone()
        assert row["area"] == "Depo-2"

    # DataMatrix okutma, mükerrer seri, düz EAN engeli ve SKT politikası
    g_drug = _make_gtin14("0869954601001")
    dm_ok = f"01{g_drug}21SER001{gs1.GS}17291231" + "10LOTX"
    assert c.post(f"/api/sessions/{sess1}/scan", headers=_auth(s1_tok),
                  json={"raw": dm_ok}).get_json()["status"] == "saved"
    assert c.post(f"/api/sessions/{sess1}/scan", headers=_auth(s1_tok),
                  json={"raw": dm_ok}).get_json()["status"] == "duplicate"
    assert c.post(f"/api/sessions/{sess1}/scan", headers=_auth(s1_tok),
                  json={"raw": g_drug}).get_json()["status"] == "rejected"

    monkeypatch.setattr(config, "EXPIRED_POLICY", "reddet")
    dm_exp = f"01{g_drug}21SER002{gs1.GS}17220101" + "10LOTX"
    assert c.post(f"/api/sessions/{sess1}/scan", headers=_auth(s1_tok),
                  json={"raw": dm_exp}).get_json()["status"] == "rejected"

    # Okutması olan oturum silinemez
    assert c.delete(f"/api/sessions/{sess1}", headers=_auth(at)).status_code == 409

    # Kapatılan oturumu sayımcı göremez, yetkili yeniden açamaz, admin açabilir
    assert c.patch(f"/api/sessions/{sess1}", headers=_auth(yt), json={"status": "kapali"}).status_code == 200
    assert c.get(f"/api/sessions/{sess1}", headers=_auth(s1_tok)).status_code == 404
    assert c.patch(f"/api/sessions/{sess1}", headers=_auth(yt), json={"status": "acik"}).status_code == 403
    assert c.patch(f"/api/sessions/{sess1}", headers=_auth(at), json={"status": "acik"}).status_code == 200


# ------------------------------------------------------------------ 6. Raporlama & Excel
def test_reports_tolerance_no_stock_and_excel_export(env, monkeypatch):
    c = env["client"]
    at = env["admin_token"]
    _, st = _create_user_and_login(c, at, "sayimci1", "sayimci")

    # Stoksuz oturum raporu ve Excel çıktısı çalışmalı
    s_free = c.post(
        "/api/sessions",
        headers=_auth(at),
        json={"name": "Stoksuz", "pharmacy_id": env["pharmacy_id"]},
    ).get_json()["id"]
    g_drug = _make_gtin14("0869954601001")
    c.post(f"/api/sessions/{s_free}/scan", headers=_auth(st),
           json={"raw": f"01{g_drug}21SER900{gs1.GS}17291231" + "10LOTA"})
    free_rep = c.get(f"/api/sessions/{s_free}/report", headers=_auth(at)).get_json()
    assert free_rep["ok"] is True
    assert free_rep["session"]["has_stock"] is False
    assert free_rep["rows"][0]["status"] == "stokta_yok"

    free_xlsx = c.get(f"/api/sessions/{s_free}/report/export", headers=_auth(at))
    assert free_xlsx.status_code == 200

    # Stoklu oturumda tolerans vs sayilmadi önceliği + formül koruması
    monkeypatch.setattr(config, "DIFF_TOLERANCE_QTY", 2)
    wb = Workbook()
    ws = wb.active
    ws.append(["Barkod", "Ürün Adı", "Stok"])
    ws.append([g_drug, "=HACKED", 1])      # hiç sayılmayacak -> tolerans=2 içinde olsa bile "sayilmadi" olmalı!
    ws.cell(ws.max_row, 2).data_type = "s"
    ws.append(["IC-100", "+TEST", 5])
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    prev = c.post("/api/stock/preview", headers=_auth(at),
                  data={"file": (buf, "s.xlsx")}, content_type="multipart/form-data").get_json()
    imp_id = c.post("/api/stock/import", headers=_auth(at), json={
        "file_id": prev["file_id"], "mapping": prev["mapping"],
        "header_row": prev["header_row"], "name": "Stok-T",
    }).get_json()["import_id"]

    s_st = c.post("/api/sessions", headers=_auth(at),
                  json={"name": "Stoklu", "stock_import_id": imp_id, "pharmacy_id": env["pharmacy_id"]}).get_json()["id"]
    c.post(f"/api/sessions/{s_st}/scan", headers=_auth(st), json={"raw": "IC-100", "qty": 4})  # fark=-1 (tolerans)

    rep = c.get(f"/api/sessions/{s_st}/report", headers=_auth(at)).get_json()
    by_key = {r["key"]: r for r in rep["rows"]}
    assert by_key[g_drug]["status"] == "sayilmadi"
    assert by_key["IC-100"]["status"] == "tolerans"

    # LOT-SKT JSON uç noktası
    lots = c.get(f"/api/sessions/{s_free}/report/lots", headers=_auth(at)).get_json()
    assert lots["ok"] is True
    assert lots["summary"]["total_rows"] == 1

    # 5 sekmeli Excel ve formül hücresi data_type='s'
    x_resp = c.get(f"/api/sessions/{s_st}/report/export", headers=_auth(at))
    assert x_resp.status_code == 200
    ewb = load_workbook(io.BytesIO(x_resp.data))
    assert ewb.sheetnames == ["Özet", "Karşılaştırma", "Farklılar", "İlaç LOT-SKT", "Okutmalar"]
    k_ws = ewb["Karşılaştırma"]
    names = {k_ws.cell(r, 1).value: k_ws.cell(r, 2) for r in range(2, k_ws.max_row + 1)}
    assert names[g_drug].data_type in ("s", "inlineStr")
    assert names[g_drug].value == "=HACKED"
    assert names["IC-100"].data_type in ("s", "inlineStr")
    assert names["IC-100"].value == "+TEST"


# ------------------------------------------------------------------ 7. Ürün, Yedek, Config & UI
def test_products_backups_config_and_ui_routes(env):
    c = env["client"]
    at = env["admin_token"]

    g1 = _make_gtin14("0869954601001")
    g2 = _make_gtin14("0869954601002")
    with db.get_conn() as conn:
        conn.execute("INSERT INTO products(key, name, kind, grp) VALUES (?,?,?,?)",
                     (g1, "Test İlaç", "urun", "İlaç"))

    # Ürün listeleme ve güncelleme + alt barkod
    plist = c.get("/api/products?q=Test", headers=_auth(at)).get_json()
    assert plist["total"] == 1

    up = c.patch(
        f"/api/products/{g1}",
        headers=_auth(at),
        json={"kind": "ilac", "grp": "Ağrı Kesici", "add_barcode": g2},
    ).get_json()
    assert up["ok"] is True
    assert up["product"]["kind"] == "ilac"
    assert g2 in up["product"]["barcodes"]

    # Yedekleme oluştur / listele / indir / path traversal engeli
    bk = c.post("/api/backups", headers=_auth(at))
    assert bk.status_code == 201
    fname = bk.get_json()["backup"]["filename"]
    blist = c.get("/api/backups", headers=_auth(at)).get_json()
    assert any(b["filename"] == fname for b in blist["backups"])
    dl = c.get(f"/api/backups/{fname}", headers=_auth(at))
    assert dl.status_code == 200
    assert dl.data.startswith(b"SQLite format 3")
    assert c.get("/api/backups/../../sayim.db", headers=_auth(at)).status_code in (400, 404)
    assert c.get("/api/backups/badname.db", headers=_auth(at)).status_code == 400

    # Config
    cfg = c.get("/api/config", headers=_auth(at)).get_json()
    assert cfg["ok"] is True
    assert "max_qty_per_scan" in cfg["config"]

    # Web Arayüzü statikleri
    root_resp = c.get("/")
    assert root_resp.status_code == 200
    assert b"/static/js/app.js" in root_resp.data
    assert c.get("/static/css/style.css").status_code == 200
    assert c.get("/static/js/app.js").status_code == 200
    assert c.get("/static/js/views/live.js").status_code == 200
    assert c.get("/static/js/views/dashboard.js").status_code == 200
    assert c.get("/static/js/views/pharmacies.js").status_code == 200


# ------------------------------------------------------------------ 8. Canlı Takip & İzolasyon
def test_live_feed_items_filters_and_sayimci_isolation(env):
    c = env["client"]
    at = env["admin_token"]

    _, yt = _create_user_and_login(c, at, "yetkili1", "yetkili")
    s1_id, s1_tok = _create_user_and_login(c, at, "sayimci1", "sayimci")
    s2_id, s2_tok = _create_user_and_login(c, at, "sayimci2", "sayimci")

    g_drug = _make_gtin14("0869954601001")
    g_prod = _make_gtin14("0869954601002")

    # Stok içe aktar (ürün adı stock_items üzerinden gelsin)
    wb = Workbook()
    ws = wb.active
    ws.append(["Barkod", "Ürün Adı", "Stok", "Tür"])
    ws.append([g_drug, "CANLI İLAÇ A", 10, "ilac"])
    ws.append([g_prod, "STOK ADI FALLBACK", 5, "urun"])
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    prev = c.post(
        "/api/stock/preview",
        headers=_auth(at),
        data={"file": (buf, "live_stok.xlsx")},
        content_type="multipart/form-data",
    ).get_json()
    imp_id = c.post(
        "/api/stock/import",
        headers=_auth(at),
        json={
            "file_id": prev["file_id"],
            "mapping": prev["mapping"],
            "header_row": prev["header_row"],
            "name": "Canlı Stok",
        },
    ).get_json()["import_id"]

    # products.name boş bırakılsa bile stock_items.name okunabilmeli
    with db.get_conn() as conn:
        conn.execute("UPDATE products SET name = NULL WHERE key = ?", (g_prod,))

    sess_id = c.post(
        "/api/sessions",
        headers=_auth(at),
        json={
            "name": "Canlı Oturum",
            "pharmacy_id": env["pharmacy_id"],
            "stock_import_id": imp_id,
            "users": [{"id": s1_id, "area": "Ön Raf"}, {"id": s2_id, "area": "Depo"}],
        },
    ).get_json()["id"]

    # sayimci1: 1 ilaç karekodu + 1 ürün okutur
    r1 = c.post(
        f"/api/sessions/{sess_id}/scan",
        headers=_auth(s1_tok),
        json={"raw": f"01{g_drug}21SERLIVE1{gs1.GS}17291231" + "10LOTLIVE"},
    ).get_json()
    assert r1["status"] == "saved"

    r2 = c.post(
        f"/api/sessions/{sess_id}/scan",
        headers=_auth(s1_tok),
        json={"raw": g_prod, "qty": 2},
    ).get_json()
    assert r2["status"] == "saved"

    # sayimci2: 1 ürün okutur + 1 ürün okutup siler
    r3 = c.post(
        f"/api/sessions/{sess_id}/scan",
        headers=_auth(s2_tok),
        json={"raw": "IC-KOD-S2", "qty": 3},
    ).get_json()
    assert r3["status"] == "saved"

    r4 = c.post(
        f"/api/sessions/{sess_id}/scan",
        headers=_auth(s2_tok),
        json={"raw": "SILINECEK-KOD", "qty": 1},
    ).get_json()
    assert r4["status"] == "saved"
    assert c.delete(
        f"/api/sessions/{sess_id}/items/{r4['item']['id']}",
        headers=_auth(s2_tok),
    ).status_code == 200

    # Admin ve Yetkili tüm kullanıcıların aktif okumalarını görür
    for tok in (at, yt):
        feed = c.get(f"/api/sessions/{sess_id}/items", headers=_auth(tok)).get_json()
        assert feed["ok"] is True
        assert "server_time" in feed
        assert feed["total"] == 3
        items = feed["items"]
        assert len(items) == 3
        assert {it["username"] for it in items} == {"sayimci1", "sayimci2"}

        by_id = {it["id"]: it for it in items}
        assert by_id[r2["item"]["id"]]["name"] == "STOK ADI FALLBACK"
        assert by_id[r2["item"]["id"]]["area"] == "Ön Raf"
        assert by_id[r2["item"]["id"]]["user_id"] == s1_id
        assert by_id[r2["item"]["id"]]["full_name"] == "Sayimci1"
        assert by_id[r3["item"]["id"]]["area"] == "Depo"

    # Filtreler: user_id, kind, q (username / area / LOT), include_deleted
    f_user = c.get(f"/api/sessions/{sess_id}/items?user_id={s2_id}", headers=_auth(yt)).get_json()
    assert f_user["total"] == 1
    assert f_user["items"][0]["key"] == "IC-KOD-S2"

    f_kind = c.get(f"/api/sessions/{sess_id}/items?kind=ilac", headers=_auth(at)).get_json()
    assert f_kind["total"] == 1
    assert f_kind["items"][0]["serial"] == "SERLIVE1"

    f_lot = c.get(f"/api/sessions/{sess_id}/items?q=LOTLIVE", headers=_auth(at)).get_json()
    assert f_lot["total"] == 1

    f_area = c.get(f"/api/sessions/{sess_id}/items?q=Depo", headers=_auth(yt)).get_json()
    assert f_area["total"] == 1
    assert f_area["items"][0]["username"] == "sayimci2"

    f_uname = c.get(f"/api/sessions/{sess_id}/items?q=sayimci1", headers=_auth(at)).get_json()
    assert f_uname["total"] == 2

    f_del = c.get(f"/api/sessions/{sess_id}/items?include_deleted=1", headers=_auth(at)).get_json()
    assert f_del["total"] == 4
    assert any(it["deleted"] == 1 and it["key"] == "SILINECEK-KOD" for it in f_del["items"])

    # Sayımcı izolasyonu: mine=0, user_id, include_deleted bypass girişimleri engellenmeli
    s1_feed = c.get(
        f"/api/sessions/{sess_id}/items?mine=0&user_id={s2_id}&include_deleted=1",
        headers=_auth(s1_tok),
    ).get_json()
    assert s1_feed["total"] == 2
    assert all(it["user_id"] == s1_id and it["deleted"] == 0 for it in s1_feed["items"])

    # Sayımcı q ile başka sayımcının kullanıcı adı/alanını aratarak kayıt çekememeli
    s1_search_other = c.get(f"/api/sessions/{sess_id}/items?q=Depo", headers=_auth(s1_tok)).get_json()
    assert s1_search_other["total"] == 0

    # Sayımcı ilerleme (progress) uç noktasına erişememeli
    assert c.get(f"/api/sessions/{sess_id}/progress", headers=_auth(s1_tok)).status_code == 403


# ------------------------------------------------------------------ 9. Canlı Ayarlar
def test_settings_get_update_persistence_and_rbac(env):
    c = env["client"]
    at = env["admin_token"]

    _, yt = _create_user_and_login(c, at, "yetkili1", "yetkili")
    _, st = _create_user_and_login(c, at, "sayimci1", "sayimci")

    # Sadece admin erişebilir
    assert c.get("/api/settings", headers=_auth(yt)).status_code == 403
    assert c.get("/api/settings", headers=_auth(st)).status_code == 403
    assert c.patch("/api/settings", headers=_auth(yt), json={"max_qty_per_scan": 10}).status_code == 403

    cur = c.get("/api/settings", headers=_auth(at)).get_json()
    assert cur["ok"] is True
    assert len(cur["settings"]) == len(config.EDITABLE_SETTINGS)

    # Geçersiz anahtar veya değerler 400 dönmeli
    assert c.patch("/api/settings", headers=_auth(at), json={"secret_key": "hack"}).status_code == 400
    assert c.patch("/api/settings", headers=_auth(at), json={"max_qty_per_scan": True}).status_code == 400
    assert c.patch("/api/settings", headers=_auth(at), json={"expired_policy": "sil"}).status_code == 400
    assert c.patch("/api/settings", headers=_auth(at), json={"diff_tolerance_pct": 150}).status_code == 400

    # Geçerli güncelleme anında /api/config ve INI dosyasına yansımalı
    upd = c.patch(
        "/api/settings",
        headers=_auth(at),
        json={
            "show_stock_to_counter": True,
            "max_qty_per_scan": 25,
            "expired_policy": "reddet",
            "diff_tolerance_pct": 2.5,
        },
    )
    assert upd.status_code == 200
    sdata = upd.get_json()["settings"]
    assert sdata["show_stock_to_counter"] is True
    assert sdata["max_qty_per_scan"] == 25
    assert sdata["expired_policy"] == "reddet"
    assert sdata["diff_tolerance_pct"] == 2.5

    live_cfg = c.get("/api/config", headers=_auth(st)).get_json()["config"]
    assert live_cfg["show_stock_to_counter"] is True
    assert live_cfg["max_qty_per_scan"] == 25
    assert live_cfg["expired_policy"] == "reddet"
    assert live_cfg["diff_tolerance_pct"] == 2.5

    with open(config.CONFIG_FILE, encoding="utf-8") as f:
        ini_text = f.read()
    assert "max_qty_per_scan = 25" in ini_text
    assert "expired_policy = reddet" in ini_text

    audits = c.get("/api/audit?limit=10", headers=_auth(at)).get_json()["items"]
    assert any(a["action"] == "ayarlar_guncellendi" for a in audits)


# ------------------------------------------------------------------ 10. Otomatik Yedek & Geri Yükleme
def test_auto_backup_on_close_and_safe_restore(env):
    import sqlite3

    c = env["client"]
    at = env["admin_token"]
    _, yt = _create_user_and_login(c, at, "yetkili1", "yetkili")
    _, st = _create_user_and_login(c, at, "sayimci1", "sayimci")

    sess1 = c.post(
        "/api/sessions",
        headers=_auth(at),
        json={"name": "İlk Oturum", "pharmacy_id": env["pharmacy_id"]},
    ).get_json()["id"]
    c.post(f"/api/sessions/{sess1}/scan", headers=_auth(st), json={"raw": "PROD-BEFORE", "qty": 2})

    # Kapatma anında otomatik yedek alınmalı
    close_resp = c.patch(
        f"/api/sessions/{sess1}",
        headers=_auth(at),
        json={"status": "kapali"},
    ).get_json()
    assert close_resp["ok"] is True
    auto_fname = close_resp.get("auto_backup")
    assert auto_fname and db._BACKUP_RE.match(auto_fname)
    assert os.path.isfile(os.path.join(config.BACKUP_DIR, auto_fname))

    # Sonradan yeni oturum açıp veri ekle
    sess2 = c.post(
        "/api/sessions",
        headers=_auth(at),
        json={"name": "Sonraki Oturum", "pharmacy_id": env["pharmacy_id"]},
    ).get_json()["id"]
    c.post(f"/api/sessions/{sess2}/scan", headers=_auth(st), json={"raw": "PROD-AFTER", "qty": 5})
    assert len(c.get("/api/sessions", headers=_auth(at)).get_json()["sessions"]) == 2

    # RBAC ve geçersiz dosya korumaları
    assert c.post(f"/api/backups/{auto_fname}/restore", headers=_auth(yt)).status_code == 403
    assert c.post(f"/api/backups/{auto_fname}/restore", headers=_auth(st)).status_code == 403
    assert c.post("/api/backups/badname.db/restore", headers=_auth(at)).status_code == 400
    assert c.post("/api/backups/sayim_20250101_000000.db/restore", headers=_auth(at)).status_code == 404

    # Geçersiz/eksik tablolu SQLite yedeği reddedilmeli
    bad_bk = os.path.join(config.BACKUP_DIR, "sayim_20260101_010101.db")
    bad_conn = sqlite3.connect(bad_bk)
    bad_conn.execute("CREATE TABLE dummy(x INT)")
    bad_conn.commit()
    bad_conn.close()
    assert c.post("/api/backups/sayim_20260101_010101.db/restore", headers=_auth(at)).status_code == 400
    os.remove(bad_bk)

    # Güvenli geri yükleme: önce güvenlik yedeği oluşturup seçili yedeğe dönmeli
    res = c.post(f"/api/backups/{auto_fname}/restore", headers=_auth(at))
    assert res.status_code == 200
    rdata = res.get_json()
    assert rdata["restored"] == auto_fname
    assert rdata["safety_backup"] != auto_fname
    assert os.path.isfile(os.path.join(config.BACKUP_DIR, rdata["safety_backup"]))

    sessions_after = c.get("/api/sessions", headers=_auth(at)).get_json()["sessions"]
    assert [s["name"] for s in sessions_after] == ["İlk Oturum"]

    # Güvenlik yedeğinin "Sonraki Oturum" kaydını koruduğunu doğrula
    safety_conn = sqlite3.connect(os.path.join(config.BACKUP_DIR, rdata["safety_backup"]))
    names_in_safety = [r[0] for r in safety_conn.execute("SELECT name FROM count_sessions").fetchall()]
    safety_conn.close()
    assert "Sonraki Oturum" in names_in_safety


# ------------------------------------------------------------------ 11. Yönetici Özet Paneli
def test_dashboard_metrics_and_rbac(env):
    c = env["client"]
    at = env["admin_token"]
    _, yt = _create_user_and_login(c, at, "yetkili1", "yetkili")
    s1_id, s1_tok = _create_user_and_login(c, at, "sayimci1", "sayimci")

    # Sayımcı özet panele erişemez
    assert c.get("/api/dashboard", headers=_auth(s1_tok)).status_code == 403

    g_drug = _make_gtin14("0869954601001")
    wb = Workbook()
    ws = wb.active
    ws.append(["Barkod", "Ürün Adı", "Stok", "Tür"])
    ws.append([g_drug, "DASH İLAÇ", 10, "ilac"])
    ws.append(["DASH-URUN", "DASH ÜRÜN", 5, "urun"])
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    prev = c.post(
        "/api/stock/preview",
        headers=_auth(at),
        data={"file": (buf, "dash_stok.xlsx")},
        content_type="multipart/form-data",
    ).get_json()
    imp_id = c.post(
        "/api/stock/import",
        headers=_auth(at),
        json={
            "file_id": prev["file_id"],
            "mapping": prev["mapping"],
            "header_row": prev["header_row"],
            "name": "Dash Stok",
        },
    ).get_json()["import_id"]

    sess_id = c.post(
        "/api/sessions",
        headers=_auth(at),
        json={
            "name": "Dash Oturum",
            "pharmacy_id": env["pharmacy_id"],
            "stock_import_id": imp_id,
            "users": [{"id": s1_id, "area": "Soğuk Zincir"}],
        },
    ).get_json()["id"]

    # SKT geçmiş ilaç + ürün okutması
    c.post(
        f"/api/sessions/{sess_id}/scan",
        headers=_auth(s1_tok),
        json={"raw": f"01{g_drug}21SERDASH1{gs1.GS}17220101" + "10LOTD"},
    )
    c.post(
        f"/api/sessions/{sess_id}/scan",
        headers=_auth(s1_tok),
        json={"raw": "DASH-URUN", "qty": 4},
    )

    for tok in (at, yt):
        resp = c.get("/api/dashboard", headers=_auth(tok))
        assert resp.status_code == 200
        d = resp.get_json()
        assert d["ok"] is True
        assert d["kpis"]["open_sessions"] == 1
        assert d["kpis"]["scans_today"] == 2
        assert d["kpis"]["units_today"] == 5
        assert d["kpis"]["expired_units"] == 1
        assert d["kpis"]["rate_per_min"] >= 0
        assert len(d["hourly"]) == 12
        assert len(d["open_sessions"]) == 1
        assert d["open_sessions"][0]["counted_of_stock"] == 2
        assert d["open_sessions"][0]["stock_products"] == 2
        assert d["open_sessions"][0]["counted_pct"] == 100.0
        assert d["areas"][0]["area"] == "Soğuk Zincir"
        assert d["areas"][0]["units"] == 5
        assert d["top_users"][0]["username"] == "sayimci1"
        assert d["top_users"][0]["units"] == 5
        assert d["kpis"]["active_pharmacies"] == 1
        assert d["open_sessions"][0]["pharmacy_name"] == "Merkez Test Eczanesi"
        assert d["network"]["port"] == config.PORT
        assert isinstance(d["network"]["lan_urls"], list)


# ------------------------------------------------------------------ 12. Tam Sayı & Negatif Engeli
def test_integer_non_negative_quantities_stock_and_scan(env):
    c = env["client"]
    at = env["admin_token"]
    _, st = _create_user_and_login(c, at, "sayimci1", "sayimci")

    # Stok yüklemede 0, 10, "10,00" kabul; -1, "2,5", 1.5 reddedilmeli
    wb = Workbook()
    ws = wb.active
    ws.append(["Barkod", "Ürün Adı", "Stok"])
    ws.append(["OK-ZERO", "SIFIR STOK", 0])
    ws.append(["OK-INT", "TAM STOK", "10,00"])
    ws.append(["BAD-NEG", "NEGATİF", -1])
    ws.append(["BAD-DEC1", "ONDALIK1", "2,5"])
    ws.append(["BAD-DEC2", "ONDALIK2", 1.5])
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    prev = c.post(
        "/api/stock/preview",
        headers=_auth(at),
        data={"file": (buf, "qty_check.xlsx")},
        content_type="multipart/form-data",
    ).get_json()
    dry = c.post(
        "/api/stock/import",
        headers=_auth(at),
        json={
            "file_id": prev["file_id"],
            "mapping": prev["mapping"],
            "header_row": prev["header_row"],
            "name": "Tam Sayı Stok",
            "dry_run": True,
        },
    ).get_json()
    assert dry["products"] == 2
    assert dry["total_qty"] == 10
    assert dry["error_count"] == 3

    imp = c.post(
        "/api/stock/import",
        headers=_auth(at),
        json={
            "file_id": prev["file_id"],
            "mapping": prev["mapping"],
            "header_row": prev["header_row"],
            "name": "Tam Sayı Stok",
            "skip_errors": True,
        },
    ).get_json()
    assert imp["ok"] is True
    items_res = c.get(f"/api/stock/imports/{imp['import_id']}", headers=_auth(at)).get_json()["items"]
    by_k = {r["key"]: r["qty"] for r in items_res}
    assert by_k["OK-ZERO"] == 0 and isinstance(by_k["OK-ZERO"], int)
    assert by_k["OK-INT"] == 10 and isinstance(by_k["OK-INT"], int)

    # Okutmada ve düzeltmede sadece >= 1 tam sayı kabul edilmeli
    sess_id = c.post(
        "/api/sessions",
        headers=_auth(at),
        json={"name": "Adet Test Oturumu", "pharmacy_id": env["pharmacy_id"]},
    ).get_json()["id"]

    for bad_qty in (0, -2, 2.5, "2,5", "1.5", True):
        bad_scan = c.post(
            f"/api/sessions/{sess_id}/scan",
            headers=_auth(st),
            json={"raw": "URUN-X", "qty": bad_qty},
        )
        assert bad_scan.status_code == 400

    ok_scan = c.post(
        f"/api/sessions/{sess_id}/scan",
        headers=_auth(st),
        json={"raw": "URUN-X", "qty": 3},
    )
    assert ok_scan.status_code == 200 and ok_scan.get_json()["item"]["qty"] == 3
    item_id = ok_scan.get_json()["item"]["id"]

    for bad_qty in (0, -1, 1.5, "2,5", True):
        bad_edit = c.patch(
            f"/api/sessions/{sess_id}/items/{item_id}",
            headers=_auth(st),
            json={"qty": bad_qty},
        )
        assert bad_edit.status_code == 400

    ok_edit = c.patch(
        f"/api/sessions/{sess_id}/items/{item_id}",
        headers=_auth(st),
        json={"qty": 7},
    )
    assert ok_edit.status_code == 200 and ok_edit.get_json()["qty"] == 7

    batch = c.post(
        f"/api/sessions/{sess_id}/scan-batch",
        headers=_auth(st),
        json={"items": [
            {"client_uuid": "bq-bad", "raw": "URUN-B1", "qty": -3},
            {"client_uuid": "bq-dec", "raw": "URUN-B2", "qty": "2.5"},
            {"client_uuid": "bq-ok", "raw": "URUN-B3", "qty": 4},
        ]},
    ).get_json()
    assert batch["saved"] == 1
    assert batch["failed"] == 2


# ------------------------------------------------------------------ 13. Eczane Yönetimi & Entegrasyon
def test_pharmacies_crud_rbac_session_requirement_and_report_integration(env):
    import sqlite3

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


# ------------------------------------------------------------------ 13. Toplu Katalog & Fiyat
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


# ------------------------------------------------------------------ 14. Mali Risk, İTS & Eczane Dışa Aktarım
def test_report_financial_skt_risk_and_its_stock_exports(env):
    from datetime import date, timedelta

    c = env["client"]
    at = env["admin_token"]
    _, st = _create_user_and_login(c, at, "exp_sayimci", "sayimci")

    g_exp = _make_gtin14("0869954601031")
    g_near = _make_gtin14("0869954601032")
    g_norm = _make_gtin14("0869954601033")
    g_prod = _make_gtin14("0869954601034")

    for bc, nm, kd, pr in [
        (g_exp, "SKT GECMIS ILAC", "ilac", "250.00"),
        (g_near, "SKT YAKIN ILAC", "ilac", "400.00"),
        (g_norm, "NORMAL ILAC", "ilac", "150.00"),
        (g_prod, "PAHALI URUN", "urun", "80.00"),
        ("FORMUL-01", "=FORMULA_URUN", "urun", "10.00"),
    ]:
        r = c.post("/api/products", headers=_auth(at), json={"barcode": bc, "name": nm, "kind": kd, "price": pr})
        assert r.status_code == 201

    wb = Workbook()
    ws = wb.active
    ws.append(["Barkod", "Ürün Adı", "Stok", "Tür"])
    ws.append([g_exp, "SKT GECMIS ILAC", 2, "ilac"])
    ws.append([g_near, "SKT YAKIN ILAC", 1, "ilac"])
    ws.append([g_norm, "NORMAL ILAC", 1, "ilac"])
    ws.append([g_prod, "PAHALI URUN", 10, "urun"])
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    prev = c.post(
        "/api/stock/preview",
        headers=_auth(at),
        data={"file": (buf, "mali_stok.xlsx")},
        content_type="multipart/form-data",
    ).get_json()
    imp_id = c.post(
        "/api/stock/import",
        headers=_auth(at),
        json={
            "file_id": prev["file_id"],
            "mapping": prev["mapping"],
            "header_row": prev["header_row"],
            "name": "Mali Risk Stok",
            "pharmacy_id": env["pharmacy_id"],
        },
    ).get_json()["import_id"]

    sid = c.post(
        "/api/sessions",
        headers=_auth(at),
        json={"name": "Mali Analiz Sayım", "pharmacy_id": env["pharmacy_id"], "stock_import_id": imp_id},
    ).get_json()["id"]

    past_yymmdd = (date.today() - timedelta(days=30)).strftime("%y%m%d")
    near_yymmdd = (date.today() + timedelta(days=20)).strftime("%y%m%d")
    far_yymmdd = (date.today() + timedelta(days=365)).strftime("%y%m%d")

    for raw_dm in [
        f"01{g_exp}21SEXP01{gs1.GS}17{past_yymmdd}10L1",
        f"01{g_near}21SNEAR1{gs1.GS}17{near_yymmdd}10L2",
        f"01{g_near}21SNEAR2{gs1.GS}17{near_yymmdd}10L2",
        f"01{g_norm}21SNORM1{gs1.GS}17{far_yymmdd}10L3",
    ]:
        res = c.post(f"/api/sessions/{sid}/scan", headers=_auth(at), json={"raw": raw_dm, "area": "Raf 1"}).get_json()
        assert res["status"] == "saved"
    assert c.post(f"/api/sessions/{sid}/scan", headers=_auth(at), json={"raw": g_prod, "qty": 2}).get_json()["status"] == "saved"
    assert c.post(f"/api/sessions/{sid}/scan", headers=_auth(at), json={"raw": "FORMUL-01", "qty": 1}).get_json()["status"] == "saved"

    # Parasal sıralama (diff_value) ve asgari fark filtresi
    rep_all = c.get(f"/api/sessions/{sid}/report?sort=diff_value", headers=_auth(at)).get_json()
    assert rep_all["summary"]["missing_value"] == 890.0   # 250 + 640
    assert rep_all["summary"]["surplus_value"] == 410.0   # 400 + 10
    assert rep_all["rows"][0]["key"] == g_prod            # |-640| en büyük
    assert rep_all["rows"][1]["key"] == g_near            # |+400| ikinci

    rep_min = c.get(f"/api/sessions/{sid}/report?min_diff_value=300", headers=_auth(at)).get_json()
    assert {r["key"] for r in rep_min["rows"]} == {g_prod, g_near}

    # LOT-SKT parasal risk ve progress özeti
    lots = c.get(f"/api/sessions/{sid}/report/lots", headers=_auth(at)).get_json()
    assert lots["summary"]["expired_value"] == 250.0
    assert lots["summary"]["near_value"] == 800.0
    assert lots["summary"]["total_risk_value"] == 1050.0
    lot_by_key = {r["key"]: r for r in lots["rows"]}
    assert lot_by_key[g_exp]["price"] == 250.0
    assert lot_by_key[g_exp]["value"] == 250.0
    assert lot_by_key[g_near]["value"] == 800.0

    prog = c.get(f"/api/sessions/{sid}/progress", headers=_auth(at)).get_json()
    assert prog["expired_value"] == 250.0
    assert prog["near_expiry_value"] == 800.0

    # Excel raporunda Özet ve İlaç LOT-SKT fiyat/tutar sütunları kaldırılmış olmalı
    rep_wb = load_workbook(io.BytesIO(c.get(f"/api/sessions/{sid}/report/export", headers=_auth(at)).data))
    ozet_map = {rep_wb["Özet"].cell(r, 1).value: rep_wb["Özet"].cell(r, 2).value for r in range(1, rep_wb["Özet"].max_row + 1)}
    assert "Eksik tutarı (TL)" not in ozet_map
    assert "Fazla tutarı (TL)" not in ozet_map
    assert "SKT'si geçmiş ilaç tutarı (TL)" not in ozet_map
    lot_ws = rep_wb["İlaç LOT-SKT"]
    lot_headers = [lot_ws.cell(1, i).value for i in range(1, lot_ws.max_column + 1)]
    assert "Birim Fiyat (TL)" not in lot_headers
    assert "Tutar (TL)" not in lot_headers

    # İTS Karekod dışa aktarım (.txt / .csv) ve yetki kontrolü
    assert c.get(f"/api/sessions/{sid}/report/export-its", headers=_auth(st)).status_code == 403
    its_txt = c.get(f"/api/sessions/{sid}/report/export-its?format=txt", headers=_auth(at))
    assert its_txt.status_code == 200
    lines = [ln for ln in its_txt.data.decode("utf-8").split("\r\n") if ln]
    assert len(lines) == 4
    assert all(ln.startswith("01") and gs1.GS in ln for ln in lines)

    its_csv = c.get(f"/api/sessions/{sid}/report/export-its?format=csv", headers=_auth(at))
    assert its_csv.status_code == 200
    csv_lines = [ln for ln in its_csv.data.decode("utf-8-sig").split("\r\n") if ln]
    assert csv_lines[0].startswith("GTIN;SeriNo;LOT;SKT;Karekod")
    assert len(csv_lines) == 5

    # Eczane Stok aktarım (.xlsx / .csv), formül koruması ve yetki (fiyat sütunu yok)
    assert c.get(f"/api/sessions/{sid}/report/export-stock", headers=_auth(st)).status_code == 403
    st_xlsx = c.get(f"/api/sessions/{sid}/report/export-stock?format=xlsx", headers=_auth(at))
    assert st_xlsx.status_code == 200
    swb = load_workbook(io.BytesIO(st_xlsx.data))
    sws = swb["Sayım Stok Aktarım"]
    assert [sws.cell(1, i).value for i in range(1, 5)] == ["Barkod", "Ürün Adı", "Sayılan Adet", "Tür"]
    srows = {sws.cell(r, 1).value: (sws.cell(r, 2), sws.cell(r, 3).value) for r in range(2, sws.max_row + 1)}
    assert srows[g_prod][1] == 2
    assert srows["FORMUL-01"][0].data_type in ("s", "inlineStr")
    assert srows["FORMUL-01"][0].value == "=FORMULA_URUN"

    st_csv = c.get(f"/api/sessions/{sid}/report/export-stock?format=csv", headers=_auth(at))
    assert st_csv.status_code == 200
    scsv_lines = st_csv.data.decode("utf-8-sig").splitlines()
    assert scsv_lines[0] == "Barkod;UrunAdi;SayilanAdet;Tur"
    assert len(scsv_lines) == 6


# ------------------------------------------------------------------ 15. Raf / Bölge Planlama & Takip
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


# ------------------------------------------------------------------ 16. Dahili İTS Proxy & Entegrasyon
def test_its_integrated_proxy_session_items_security_and_rbac(env, monkeypatch):
    import requests

    c = env["client"]
    at = env["admin_token"]
    _, st = _create_user_and_login(c, at, "its_sayimci", "sayimci")

    # Sayımci tüm İTS uç noktalarından engellenmeli
    assert c.get("/api/its/health", headers=_auth(st)).status_code == 403
    assert c.post("/api/its/token", headers=_auth(st), json={}).status_code == 403
    assert c.post("/api/its/notify", headers=_auth(st), json={}).status_code == 403
    assert c.get("/api/its/session-items/1", headers=_auth(st)).status_code == 403

    # Sağlık & statik modül kontrolü
    hlth = c.get("/api/its/health", headers=_auth(at)).get_json()
    assert hlth["ok"] is True
    assert hlth["mode"] == "integrated"
    assert c.get("/static/js/views/its.js").status_code == 200

    # SSRF / izin verilmeyen uç nokta & geçersiz ortam engeli
    for bad_ep in ("/evil", "http://127.0.0.1/x", "/../admin"):
        r_bad = c.post(
            "/api/its/notify",
            headers=_auth(at),
            json={
                "environment": "test",
                "username": "86800010000010000",
                "password": "secret",
                "endpoint": bad_ep,
                "payload": {},
            },
        )
        assert r_bad.status_code == 400

    r_bad_env = c.post(
        "/api/its/token",
        headers=_auth(at),
        json={"environment": "http://localhost:9999", "username": "86800010000010000", "password": "secret"},
    )
    assert r_bad_env.status_code == 400

    # Sahte upstream HTTP istemcisiyle token, notify, 422 ve ağ hatası testi
    class FakeResp:
        def __init__(self, status_code, payload):
            self.status_code = status_code
            self._payload = payload
            self.ok = 200 <= status_code < 300
            self.text = str(payload)

        def json(self):
            return self._payload

    calls = []

    def fake_post(url, json=None, headers=None, timeout=None):
        calls.append({"url": url, "json": json, "headers": headers})
        if url.endswith("/token/app/token/"):
            return FakeResp(200, {"token": "eyJhbGciOiJIUzI1NiJ9.mocktoken"})
        if url == "https://its2.saglik.gov.tr/reference/app/verify/":
            return FakeResp(200, {"notificationId": 77, "productList": [{"gtin": "08699546010011", "sn": "SER1", "uc": "00000"}]})
        return FakeResp(422, {"fc": "10209", "fm": "İş kuralı hatası"})

    monkeypatch.setattr(requests, "post", fake_post)

    tok_res = c.post(
        "/api/its/token",
        headers=_auth(at),
        json={"environment": "test", "username": "86800010000010000", "password": "gizli-its-sifre"},
    )
    assert tok_res.status_code == 200
    assert tok_res.get_json()["success"] is True
    assert tok_res.get_json()["token_preview"].startswith("eyJhbGciOiJI")
    assert calls[0]["url"] == "https://itstest2.saglik.gov.tr/token/app/token/"

    ntf_res = c.post(
        "/api/its/notify",
        headers=_auth(at),
        json={
            "environment": "live",
            "username": "86800010000010000",
            "password": "gizli-its-sifre",
            "endpoint": "/reference/app/verify/",
            "payload": {"productList": [{"gtin": "08699546010011", "sn": "SER1", "xd": "2029-12-31", "bn": "L1"}]},
        },
    )
    assert ntf_res.status_code == 200
    nj = ntf_res.get_json()
    assert nj["success"] is True
    assert nj["status_code"] == 200
    assert nj["its_response"]["notificationId"] == 77
    assert calls[-1]["url"] == "https://its2.saglik.gov.tr/reference/app/verify/"
    assert calls[-1]["headers"]["Authorization"].startswith("Bearer eyJ")

    # Audit log asla İTS parolasını saklamamalı
    with db.get_conn() as conn:
        logs = conn.execute("SELECT action, detail FROM audit_log WHERE action LIKE 'its_%'").fetchall()
        assert len(logs) >= 2
        assert all("gizli-its-sifre" not in (r["detail"] or "") for r in logs)

    # İTS iş kuralı hatası (422) proxy içinden success=False + ham its_response ile iletilmeli
    ntf_422 = c.post(
        "/api/its/notify",
        headers=_auth(at),
        json={
            "environment": "test",
            "username": "86800010000010000",
            "password": "gizli-its-sifre",
            "endpoint": "/common/app/accept/",
            "payload": {"productList": []},
        },
    )
    assert ntf_422.status_code == 200
    assert ntf_422.get_json()["success"] is False
    assert ntf_422.get_json()["status_code"] == 422
    assert ntf_422.get_json()["its_response"]["fc"] == "10209"

    # Ağ hatası -> 503
    def fail_post(*args, **kwargs):
        raise requests.RequestException("bağlantı zaman aşımı")

    monkeypatch.setattr(requests, "post", fail_post)
    r_503 = c.post(
        "/api/its/notify",
        headers=_auth(at),
        json={
            "environment": "test",
            "username": "86800010000010000",
            "password": "gizli-its-sifre",
            "endpoint": "/common/app/accept/",
            "payload": {"productList": []},
        },
    )
    assert r_503.status_code == 503

    # Oturumdan seri numaralı ilaç karekodlarını çekme
    sid = c.post(
        "/api/sessions",
        headers=_auth(at),
        json={"name": "İTS Aktarım Oturumu", "pharmacy_id": env["pharmacy_id"]},
    ).get_json()["id"]
    g_drug = _make_gtin14("0869954601055")
    c.post(f"/api/sessions/{sid}/scan", headers=_auth(at), json={"raw": f"01{g_drug}21SERITS99{gs1.GS}1729123110LOT99"})
    c.post(f"/api/sessions/{sid}/scan", headers=_auth(at), json={"raw": "DUZ-URUN-1", "qty": 2})

    si_res = c.get(f"/api/its/session-items/{sid}", headers=_auth(at)).get_json()
    assert si_res["ok"] is True
    assert si_res["session"]["pharmacy_gln"] == "8680001000001"
    assert si_res["total"] == 1
    assert si_res["items"][0]["gtin"] == g_drug
    assert si_res["items"][0]["sn"] == "SERITS99"
    assert si_res["items"][0]["xd"] == "2029-12-31"
    assert si_res["items"][0]["bn"] == "LOT99"


# ------------------------------------------------------------------ 18. Sayım Ekranı Excel Aktarımı
def test_scan_excel_import_datamatrix_and_barcode_quantities(env):
    c = env["client"]
    at = env["admin_token"]
    s1_id, s1_tok = _create_user_and_login(c, at, "sayimci_xl", "sayimci")

    g_drug = _make_gtin14("0869954601011")
    ean_prod = "869954601012" + str(gs1.check_digit("869954601012"))
    gtin_prod = "0" + ean_prod
    ean_prod2 = "869954601013" + str(gs1.check_digit("869954601013"))
    gtin_prod2 = "0" + ean_prod2

    with db.get_conn() as conn:
        conn.execute(
            "INSERT INTO products(key, name, kind) VALUES (?,?,?), (?,?,?), (?,?,?)",
            (g_drug, "TEST İLAÇ TABLET", "ilac", gtin_prod, "DERMOKOZMETİK KREM", "urun", gtin_prod2, "MEDİKAL BANDAJ", "urun"),
        )

    sess_res = c.post(
        "/api/sessions",
        headers=_auth(at),
        json={
            "name": "Excel Sayım Oturumu",
            "pharmacy_id": env["pharmacy_id"],
            "zones": ["Ön Raf", "Depo"],
            "users": [{"id": s1_id, "area": "Ön Raf"}],
        },
    ).get_json()
    sid = sess_res["id"]

    # Şablon indirme
    tpl = c.get("/api/sessions/import-template", headers=_auth(s1_tok))
    assert tpl.status_code == 200
    tpl_wb = load_workbook(io.BytesIO(tpl.data))
    assert tpl_wb.active.cell(1, 1).value == "Barkod / Karekod"

    # Excel hazırla: başlık + DataMatrix (Excel _x001D_ kaçışlı ve GS'siz; B=25 olsa bile 1 adet) + Barkod (B=10) + Barkod (B boş -> 1) + hatalılar
    dm1 = f"01{g_drug}21SERXL001_x001D_1729123110LOTXL1"
    dm2 = f"01{g_drug}21SERXL0021729123110LOTXL1"
    ean_drug = g_drug[1:]  # 13 haneli barkod karşılığı

    wb = Workbook()
    ws = wb.active
    ws.append(["Barkod / Karekod", "Adet"])
    ws.append([dm1, ""])            # DataMatrix -> 1 adet
    ws.append([dm2, 25])            # DataMatrix karşısında 25 yazsa bile -> 1 adet!
    ws.append([dm1, ""])            # Mükerrer seri -> atlanmalı
    ws.append([ean_prod, 10])       # Barkod + B sütununda 10 -> 10 adet!
    ws.append([ean_prod2, ""])      # Barkod + B sütunu boş -> 1 adet
    ws.append([ean_drug, 4])        # İlaç barkodu + B sütununda 4 -> allow_drug_barcode=1 ile 4 adet
    ws.append([ean_prod, 0])        # B sütununda 0 -> hatalı satır
    ws.append([ean_prod, "abc"])    # B sütununda metin -> hatalı satır
    ws.append(["", 5])              # A sütunu boş -> hatalı satır

    def make_buf(workbook):
        b = io.BytesIO()
        workbook.save(b)
        b.seek(0)
        return b

    # 1) dry_run=1 veritabanına hiçbir kayıt yazmamalı
    dry = c.post(
        f"/api/sessions/{sid}/import-excel",
        headers=_auth(s1_tok),
        data={"file": (make_buf(wb), "sayim.xlsx"), "dry_run": "1"},
        content_type="multipart/form-data",
    ).get_json()
    assert dry["ok"] is True
    assert dry["dry_run"] is True
    assert dry["header_skipped"] is True
    assert dry["datamatrix_count"] == 2
    assert dry["barcode_count"] == 3
    assert dry["barcode_units"] == 15  # 10 + 1 + 4
    assert dry["total_units"] == 17    # 2 + 15
    assert dry["error_count"] == 4     # 1 mükerrer + 3 geçersiz
    assert dry["duplicate_count"] == 1

    items_before = c.get(f"/api/sessions/{sid}/items?mine=1", headers=_auth(s1_tok)).get_json()
    assert items_before["total"] == 0

    # allow_drug_barcode=0 ise ilaç düz barkodu reddedilmeli
    dry_strict = c.post(
        f"/api/sessions/{sid}/import-excel",
        headers=_auth(s1_tok),
        data={"file": (make_buf(wb), "sayim.xlsx"), "dry_run": "1", "allow_drug_barcode": "0"},
        content_type="multipart/form-data",
    ).get_json()
    assert dry_strict["ok"] is True
    assert dry_strict["barcode_count"] == 2
    assert dry_strict["barcode_units"] == 11
    assert dry_strict["error_count"] == 5

    # 2) Gerçek aktarım (dry_run=0)
    imp = c.post(
        f"/api/sessions/{sid}/import-excel",
        headers=_auth(s1_tok),
        data={"file": (make_buf(wb), "sayim.xlsx"), "dry_run": "0"},
        content_type="multipart/form-data",
    ).get_json()
    assert imp["ok"] is True
    assert imp["saved"] == 5
    assert imp["datamatrix_count"] == 2
    assert imp["barcode_count"] == 3
    assert imp["barcode_units"] == 15
    assert imp["total_units"] == 17
    assert imp["error_count"] == 4

    # Bölge durumu 'sayiliyor' olmalı ve adetler doğru kaydedilmeli
    z_front = next(z for z in imp["zones"] if z["name"] == "Ön Raf")
    assert z_front["status"] == "sayiliyor"
    assert z_front["units"] == 17

    rep = c.get(f"/api/sessions/{sid}/report", headers=_auth(at)).get_json()
    by_key = {r["key"]: r["counted"] for r in rep["rows"]}
    assert by_key[g_drug] == 6       # 2 DataMatrix (1+1) + 1 barkod satırı (4)
    assert by_key[gtin_prod] == 10   # B sütununda 10
    assert by_key[gtin_prod2] == 1   # B sütunu boş -> 1

    # 3) Başlıksız CSV dosyası (1. satırdan doğrudan veri başlar, ham GS karakterli karekod + barkod)
    dm3 = f"01{g_drug}21SERXL003{gs1.GS}1729123110LOTXL1"
    csv_content = f"{dm3};\n{ean_prod};7\n".encode()
    csv_imp = c.post(
        f"/api/sessions/{sid}/import-excel",
        headers=_auth(s1_tok),
        data={"file": (io.BytesIO(csv_content), "ek_sayim.csv")},
        content_type="multipart/form-data",
    ).get_json()
    assert csv_imp["ok"] is True
    assert csv_imp["header_skipped"] is False
    assert csv_imp["saved"] == 2
    assert csv_imp["datamatrix_count"] == 1
    assert csv_imp["barcode_units"] == 7
    assert csv_imp["total_units"] == 8

    # Kilitli oturumda Excel aktarımı engellenmeli (409)
    c.patch(f"/api/sessions/{sid}", headers=_auth(at), json={"status": "kilitli"})
    locked_res = c.post(
        f"/api/sessions/{sid}/import-excel",
        headers=_auth(s1_tok),
        data={"file": (io.BytesIO(csv_content), "ek_sayim.csv")},
        content_type="multipart/form-data",
    )
    assert locked_res.status_code == 409


# ------------------------------------------------------------------ 19. Saha Karşılaştırma, Kontrol Listesi, Birleştirme, Manuel & İTS Mutabakat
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


def test_step3_regulatory_expiry_actions_and_trend(env):
    from datetime import date, timedelta

    c = env["client"]
    at = env["admin_token"]
    ph_id = env["pharmacy_id"]

    g_red = _make_gtin14("0869954677001")
    g_cold = _make_gtin14("0869954677002")
    g_norm = _make_gtin14("0869954677003")

    # 1) Kırmızı reçete ve soğuk zincir ürün tanımlama + filtreleme
    r1 = c.post(
        "/api/products",
        headers=_auth(at),
        json={
            "barcode": g_red,
            "name": "MORFIN HCL AMPUL",
            "kind": "ilac",
            "reg_type": "kirmizi",
            "cold_chain": False,
            "company": "ALFA ILAC",
            "price": "450.00",
        },
    )
    assert r1.status_code == 201
    assert r1.get_json()["product"]["reg_type"] == "kirmizi"

    r2 = c.post(
        "/api/products",
        headers=_auth(at),
        json={
            "barcode": g_cold,
            "name": "INSULIN KALEM",
            "kind": "ilac",
            "reg_type": "mor",
            "cold_chain": True,
            "company": "BETA BIOTECH",
            "price": "1200.00",
        },
    )
    assert r2.status_code == 201
    assert r2.get_json()["product"]["cold_chain"] is True

    c.post(
        "/api/products",
        headers=_auth(at),
        json={"barcode": g_norm, "name": "VITAMIN C", "kind": "urun", "price": "100.00"},
    )

    spec_list = c.get("/api/products?special=1", headers=_auth(at)).get_json()
    assert spec_list["total"] == 2
    assert spec_list["special_total"] == 2
    cold_list = c.get("/api/products?cold_chain=1", headers=_auth(at)).get_json()
    assert cold_list["total"] == 1 and cold_list["items"][0]["key"] == g_cold

    # Stok kaydı oluştur
    wb = Workbook()
    ws = wb.active
    ws.append(["Barkod", "Ürün Adı", "Stok"])
    ws.append([g_red, "MORFIN HCL AMPUL", 3])
    ws.append([g_cold, "INSULIN KALEM", 2])
    ws.append([g_norm, "VITAMIN C", 10])
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    prev = c.post(
        "/api/stock/preview",
        headers=_auth(at),
        data={"file": (buf, "stok_step3.xlsx")},
        content_type="multipart/form-data",
    ).get_json()
    imp_id = c.post(
        "/api/stock/import",
        headers=_auth(at),
        json={
            "file_id": prev["file_id"],
            "mapping": prev["mapping"],
            "header_row": prev["header_row"],
            "name": "Step3 Stok",
            "pharmacy_id": ph_id,
        },
    ).get_json()["import_id"]

    # Önceki sayım oturumu (Trend analizi için)
    sid_prev = c.post(
        "/api/sessions",
        headers=_auth(at),
        json={"name": "Ekim Sayımı", "pharmacy_id": ph_id, "stock_import_id": imp_id},
    ).get_json()["id"]
    c.post(f"/api/sessions/{sid_prev}/scan", headers=_auth(at), json={"raw": g_norm, "qty": 7})
    c.patch(f"/api/sessions/{sid_prev}", headers=_auth(at), json={"status": "kapali"})

    # Güncel sayım oturumu
    sid_curr = c.post(
        "/api/sessions",
        headers=_auth(at),
        json={"name": "Kasım Sayımı", "pharmacy_id": ph_id, "stock_import_id": imp_id},
    ).get_json()["id"]

    exp_past = (date.today() - timedelta(days=15)).strftime("%y%m%d")
    exp_near = (date.today() + timedelta(days=25)).strftime("%y%m%d")
    dm_red = f"01{g_red}21SNRED01{gs1.GS}17{exp_past}10LOTR1"
    dm_cold = f"01{g_cold}21SNCOLD1{gs1.GS}17{exp_near}10LOTC1"

    sc_cold = c.post(f"/api/sessions/{sid_curr}/scan", headers=_auth(at), json={"raw": dm_cold}).get_json()
    assert sc_cold["ok"] is True
    assert sc_cold["cold_chain"] is True and sc_cold["reg_type"] == "mor"
    c.post(f"/api/sessions/{sid_curr}/scan", headers=_auth(at), json={"raw": dm_red})
    c.post(f"/api/sessions/{sid_curr}/scan", headers=_auth(at), json={"raw": g_norm, "qty": 8})

    rep = c.get(f"/api/sessions/{sid_curr}/report", headers=_auth(at)).get_json()
    assert rep["summary"]["special_products"] == 2
    assert rep["summary"]["special_diff_products"] == 2
    assert rep["summary"]["cold_chain_diff_products"] == 1

    # 2) İmha & İade Aksiyon Listesi (Firma bazlı)
    ea = c.get(f"/api/sessions/{sid_curr}/report/expiry-actions?days=60", headers=_auth(at)).get_json()
    assert ea["ok"] is True
    assert ea["summary"]["expired_units"] == 1
    assert ea["summary"]["near_units"] == 1
    assert ea["summary"]["expired_value"] == 450.0
    assert ea["summary"]["near_value"] == 1200.0
    assert ea["summary"]["company_count"] == 2

    ea_xlsx = c.get(f"/api/sessions/{sid_curr}/report/export-expiry-actions?days=60&format=xlsx", headers=_auth(at))
    assert ea_xlsx.status_code == 200
    ea_wb = load_workbook(io.BytesIO(ea_xlsx.data))
    assert ea_wb.sheetnames == ["Firma Bazlı Özet", "İmha Listesi", "İade Listesi"]

    ea_txt = c.get(f"/api/sessions/{sid_curr}/report/export-expiry-actions?days=60&format=txt&bucket=expired", headers=_auth(at))
    assert ea_txt.status_code == 200 and b"SNRED01" in ea_txt.data

    # 3) Dönemsel Sayım Karşılaştırması (Trend & Kronik Fire)
    tr = c.get(f"/api/sessions/{sid_curr}/report/trend", headers=_auth(at)).get_json()
    assert tr["ok"] is True
    assert tr["previous_session"]["id"] == sid_prev
    assert tr["kpis"]["prev_counted_total"] == 7
    assert tr["kpis"]["curr_counted_total"] == 10
    assert tr["kpis"]["delta_units"] == 3
    # g_red, g_cold ve g_norm her iki oturumda da stoktan eksik
    chronic_keys = {x["key"] for x in tr["chronic_missing"]}
    assert g_norm in chronic_keys and g_red in chronic_keys


def test_step4_double_blind_anomalies_and_digital_signatures(env, monkeypatch):
    c = env["client"]
    at = env["admin_token"]
    ph_id = env["pharmacy_id"]
    monkeypatch.setattr(config, "ANOMALY_HIGH_QTY", 30)

    u1_id, u1_tok = _create_user_and_login(c, at, "blind_u1", "sayimci")
    u2_id, u2_tok = _create_user_and_login(c, at, "blind_u2", "sayimci")

    g_drug = _make_gtin14("0869954688001")
    g_otc = _make_gtin14("0869954688002")
    c.post("/api/products", headers=_auth(at), json={"barcode": g_drug, "name": "KÖR TEST İLAÇ", "kind": "ilac"})
    c.post("/api/products", headers=_auth(at), json={"barcode": g_otc, "name": "KÖR TEST ÜRÜN", "kind": "urun"})

    # 1) Çift Kör Oturum: u1 -> 1. Tur, u2 -> 2. Tur
    sid = c.post(
        "/api/sessions",
        headers=_auth(at),
        json={
            "name": "Çift Kör Denetim Oturumu",
            "pharmacy_id": ph_id,
            "blind_mode": True,
            "users": [
                {"id": u1_id, "area": "Psikotrop Rafı", "count_pass": 1},
                {"id": u2_id, "area": "Psikotrop Rafı", "count_pass": 2},
            ],
        },
    ).get_json()["id"]

    dm_same = f"01{g_drug}21SNBLIND01{gs1.GS}1729123110LOTB1"
    # Aynı seri 1. Turda u1 tarafından okutulur; tekrar okutursa reddedilir
    s_p1 = c.post(f"/api/sessions/{sid}/scan", headers=_auth(u1_tok), json={"raw": dm_same}).get_json()
    assert s_p1["ok"] is True and s_p1["count_pass"] == 1
    assert "product_total" not in s_p1["counted"]  # Kör modda diğer okumalar gizli
    dup_p1 = c.post(f"/api/sessions/{sid}/scan", headers=_auth(u1_tok), json={"raw": dm_same}).get_json()
    assert dup_p1["ok"] is False and dup_p1["status"] == "duplicate"

    # Aynı seri 2. Turda u2 tarafından bağımsız olarak başarıyla okutulabilir!
    s_p2 = c.post(f"/api/sessions/{sid}/scan", headers=_auth(u2_tok), json={"raw": dm_same}).get_json()
    assert s_p2["ok"] is True and s_p2["count_pass"] == 2

    # Düz barkodda uyuşmazlık ve yüksek adet anomalisi (u1: 5 adet, u2: 45 adet -> anomali >= 30)
    c.post(f"/api/sessions/{sid}/scan", headers=_auth(u1_tok), json={"raw": g_otc, "qty": 5})
    c.post(f"/api/sessions/{sid}/scan", headers=_auth(u2_tok), json={"raw": g_otc, "qty": 45})

    bl = c.get(f"/api/sessions/{sid}/blind-comparison", headers=_auth(at)).get_json()
    assert bl["ok"] is True
    assert bl["summary"]["matched"] == 1
    assert bl["summary"]["conflicts"] == 1

    # 2) Anomali denetimi kontrolü (hem yüksek adet hem çift kör farkı yakalanmalı)
    anom = c.get(f"/api/sessions/{sid}/anomalies", headers=_auth(at)).get_json()
    assert anom["ok"] is True
    anom_types = {a["type"] for a in anom["anomalies"]}
    assert "yuksek_adet" in anom_types
    assert "cift_kor_fark" in anom_types

    # Hakem onayı ile çift kör uyuşmazlığını çözme
    res_ok = c.post(
        f"/api/sessions/{sid}/blind-resolve",
        headers=_auth(at),
        json={"key": g_otc, "resolved_qty": 6, "note": "Hakem yerinde saydı: 6 adet"},
    )
    assert res_ok.status_code == 200
    rep_after = c.get(f"/api/sessions/{sid}/report", headers=_auth(at)).get_json()
    assert rep_after["summary"]["blind_conflicts"] == 0
    assert rep_after["summary"]["blind_resolved"] == 1
    otc_row = next(r for r in rep_after["rows"] if r["key"] == g_otc)
    assert otc_row["counted"] == 6

    # 3) Dijital İmzalı Resmi Tutanak ve SHA-256 doğrulama kodu
    fake_png = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
    sig_post = c.post(
        f"/api/sessions/{sid}/signatures",
        headers=_auth(at),
        json={
            "role_key": "eczaci",
            "signer_name": "Ecz. Mehmet Kaya",
            "signer_title": "Mesul Müdür",
            "signature_data": fake_png,
        },
    )
    assert sig_post.status_code == 201
    sigs = c.get(f"/api/sessions/{sid}/signatures", headers=_auth(at)).get_json()
    assert sigs["signatures"]["eczaci"]["hash_valid"] is True

    # İmzadan sonra okutma değişirse hash_valid=False olmalı (kurcalama tespiti)
    c.post(f"/api/sessions/{sid}/scan", headers=_auth(u1_tok), json={"raw": g_otc, "qty": 1})
    # resolved_qty varken nihai counted değişmez ama yeni bir ürün eklenirse değişir:
    g_extra = _make_gtin14("0869954688009")
    c.post(f"/api/sessions/{sid}/scan", headers=_auth(u1_tok), json={"raw": g_extra, "qty": 2})
    sigs_after = c.get(f"/api/sessions/{sid}/signatures", headers=_auth(at)).get_json()
    assert sigs_after["signatures"]["eczaci"]["hash_valid"] is False


def test_step5_sse_events_integrity_and_scheduled_backup(env, monkeypatch):
    from datetime import datetime, timedelta
    import events

    c = env["client"]
    at = env["admin_token"]
    _, st = _create_user_and_login(c, at, "sse_counter", "sayimci")

    # 1) SSE kimlik doğrulama (tek kullanımlık bilet + Bearer başlığı), RBAC ve olay yayını
    assert c.get("/api/events").status_code == 401
    assert c.get(f"/api/events?token={at}&once=1").status_code == 401
    assert c.post("/api/events/ticket", headers=_auth(st)).status_code == 403
    assert c.get("/api/events?once=1", headers=_auth(st)).status_code == 403

    with events.subscribe() as sub_q:
        events.publish("scan", session_id=42, item_id=99)
        msg = sub_q.get_nowait()
        assert msg["type"] == "scan" and msg["session_id"] == 42

    t_res = c.post("/api/events/ticket", headers=_auth(at))
    assert t_res.status_code == 200
    ticket = t_res.get_json()["ticket"]

    sse_res = c.get(f"/api/events?ticket={ticket}&once=1")
    assert sse_res.status_code == 200
    assert sse_res.mimetype == "text/event-stream"
    body_txt = sse_res.get_data(as_text=True)
    assert "event: connected" in body_txt

    # Tek kullanımlık bilet ikinci kez kullanılamaz
    assert c.get(f"/api/events?ticket={ticket}&once=1").status_code == 401

    # 2) Veritabanı bütünlük kontrolü (aktif DB + yedek dosyası)
    assert c.get("/api/system/integrity", headers=_auth(st)).status_code == 403
    ic_res = c.get("/api/system/integrity", headers=_auth(at)).get_json()
    assert ic_res["ok"] is True
    assert ic_res["integrity"]["ok"] is True
    assert ic_res["integrity"]["status"] == "ok"

    # 3) Otomatik zamanlanmış yedekleme ve yedek doğrulama
    monkeypatch.setattr(config, "AUTO_BACKUP_HOURS", 6)
    first_auto = flask_app.run_scheduled_backup_if_due()
    assert first_auto is not None and first_auto["integrity_ok"] is True

    # Süresi dolmadan tekrar çağrılırsa gereksiz yedek almamalı
    assert flask_app.run_scheduled_backup_if_due() is None

    # 7 saat sonrası simüle edildiğinde yeni zamanlanmış yedek almalı
    future_dt = datetime.now() + timedelta(hours=7)
    second_auto = flask_app.run_scheduled_backup_if_due(now_dt=future_dt)
    assert second_auto is not None and second_auto["integrity_ok"] is True

    ver_res = c.get(f"/api/backups/{second_auto['filename']}/verify", headers=_auth(at)).get_json()
    assert ver_res["ok"] is True and ver_res["integrity"]["ok"] is True


def test_senior_review_hardening_fixes(env, monkeypatch):
    import base64
    import requests
    import events

    c = env["client"]
    at = env["admin_token"]
    _, yt = _create_user_and_login(c, at, "rev_yetkili", "yetkili")

    # 1) İTS 401/403 hatası yerel oturumu düşürmemeli: 502 + code="its_auth_failed" dönmeli
    class FakeUnauthResp:
        status_code = 401
        ok = False
        text = '{"error":"invalid_credentials"}'

        def json(self):
            return {"error": "invalid_credentials"}

    monkeypatch.setattr(requests, "post", lambda *a, **kw: FakeUnauthResp())

    tok_bad = c.post(
        "/api/its/token",
        headers=_auth(yt),
        json={"environment": "test", "username": "86800010000010000", "password": "yanlis-its-parolasi"},
    )
    assert tok_bad.status_code == 502
    tb_json = tok_bad.get_json()
    assert tb_json["ok"] is False
    assert tb_json["code"] == "its_auth_failed"
    assert tb_json["upstream_status"] == 401

    ntf_bad = c.post(
        "/api/its/notify",
        headers=_auth(yt),
        json={
            "environment": "test",
            "username": "86800010000010000",
            "password": "yanlis-its-parolasi",
            "endpoint": "/common/app/accept/",
            "payload": {"productList": []},
        },
    )
    assert ntf_bad.status_code == 502
    assert ntf_bad.get_json()["code"] == "its_auth_failed"
    # Kullanıcının kendi yerel Sayım oturumu hâlâ açık kalmalı
    assert c.get("/api/me", headers=_auth(yt)).status_code == 200

    its_js = c.get("/static/js/views/its.js").get_data(as_text=True)
    assert "skipAuthRedirect: true" in its_js
    assert "JSON.stringify(st.config)" not in its_js

    # 2) Ölçek ve açık SSE akışında periyodik token geçerliliği kontrolü
    assert config.WAITRESS_THREADS >= 32
    assert events.MAX_SUBSCRIBERS <= 8

    monkeypatch.setattr(flask_app, "SSE_TOKEN_RECHECK_SEC", 0.0)
    _, temp_yt = _create_user_and_login(c, at, "sse_expire_user", "yetkili")
    sse_ticket = c.post("/api/events/ticket", headers=_auth(temp_yt)).get_json()["ticket"]
    resp_stream = c.get(f"/api/events?ticket={sse_ticket}", buffered=False)
    assert resp_stream.status_code == 200
    it = iter(resp_stream.response)
    first_chunk = next(it)
    if isinstance(first_chunk, bytes):
        first_chunk = first_chunk.decode("utf-8")
    assert "event: connected" in first_chunk

    # Akış açıkken token iptal edilir (çıkış yapılır) ve yeni olay yayınlanır -> akış anında kapanmalı
    c.post("/api/logout", headers=_auth(temp_yt))
    events.publish("scan", session_id=1, item_id=1)
    second_chunk = next(it)
    if isinstance(second_chunk, bytes):
        second_chunk = second_chunk.decode("utf-8")
    assert "event: expired" in second_chunk
    assert list(it) == []
    resp_stream.close()

    # 3) Excel dry_run önizlemesi SQLite üzerinde tek bir yazma/kilit (INSERT/UPDATE/DELETE) çalıştırmamalı
    sid = c.post(
        "/api/sessions",
        headers=_auth(at),
        json={"name": "Kilitsiz Excel Test", "pharmacy_id": env["pharmacy_id"]},
    ).get_json()["id"]

    ean_prod = "869954609901" + str(gs1.check_digit("869954609901"))
    g_drug = _make_gtin14("0869954609902")
    wb = Workbook()
    ws = wb.active
    ws.append(["Barkod / Karekod", "Adet"])
    for i in range(1, 151):
        ws.append([f"01{g_drug}21SNFAST{i:04d}1729123110LOTF", ""])
    ws.append([ean_prod, 12])

    def _wb_bytes():
        b = io.BytesIO()
        wb.save(b)
        b.seek(0)
        return b

    sql_statements: list[str] = []
    real_connect = db.connect

    def traced_connect():
        conn = real_connect()
        conn.set_trace_callback(sql_statements.append)
        return conn

    monkeypatch.setattr(db, "connect", traced_connect)
    dry_res = c.post(
        f"/api/sessions/{sid}/import-excel",
        headers=_auth(yt),
        data={"file": (_wb_bytes(), "buyuk_onizleme.xlsx"), "dry_run": "1"},
        content_type="multipart/form-data",
    ).get_json()
    assert dry_res["ok"] is True
    assert dry_res["valid_count"] == 151
    assert dry_res["total_units"] == 162
    upper_sqls = [s.strip().upper() for s in sql_statements]
    assert not any(s.startswith(("INSERT", "UPDATE", "DELETE", "BEGIN IMMEDIATE")) for s in upper_sqls)

    monkeypatch.setattr(db, "connect", real_connect)
    commit_res = c.post(
        f"/api/sessions/{sid}/import-excel",
        headers=_auth(yt),
        data={"file": (_wb_bytes(), "buyuk_onizleme.xlsx"), "dry_run": "0"},
        content_type="multipart/form-data",
    ).get_json()
    assert commit_res["ok"] is True
    assert commit_res["saved"] == 151
    assert commit_res["total_units"] == 162

    # 4) Kapalı oturumda dijital imza ekleme/silme engeli ve gerçek PNG başlık doğrulaması
    valid_png = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
    fake_png_prefix = "data:image/png;base64," + base64.b64encode(b"NOT_A_REAL_PNG_FILE" * 4).decode("ascii")
    bad_b64_png = "data:image/png;base64," + ("@@@" * 25)

    assert c.post(
        f"/api/sessions/{sid}/signatures",
        headers=_auth(yt),
        json={"role_key": "sorumlu", "signer_name": "Test Uzman", "signature_data": fake_png_prefix},
    ).status_code == 400
    assert c.post(
        f"/api/sessions/{sid}/signatures",
        headers=_auth(yt),
        json={"role_key": "sorumlu", "signer_name": "Test Uzman", "signature_data": bad_b64_png},
    ).status_code == 400
    assert c.post(
        f"/api/sessions/{sid}/signatures",
        headers=_auth(yt),
        json={"role_key": "sorumlu", "signer_name": "Test Uzman", "signature_data": valid_png},
    ).status_code == 201

    assert c.patch(f"/api/sessions/{sid}", headers=_auth(yt), json={"status": "kapali"}).status_code == 200
    assert c.post(
        f"/api/sessions/{sid}/signatures",
        headers=_auth(yt),
        json={"role_key": "sorumlu", "signer_name": "Sahte Üzerine Yazma", "signature_data": valid_png},
    ).status_code == 409
    assert c.post(
        f"/api/sessions/{sid}/signatures",
        headers=_auth(at),
        json={"role_key": "eczaci", "signer_name": "Kapalı Sonrası İmza", "signature_data": valid_png},
    ).status_code == 409
    assert c.delete(f"/api/sessions/{sid}/signatures/sorumlu", headers=_auth(at)).status_code == 409

    # 5) HTTP güvenlik başlıkları, CSP uyumu ve login IP bazlı rate-limit
    index_res = c.get("/")
    assert index_res.headers.get("X-Content-Type-Options") == "nosniff"
    assert index_res.headers.get("X-Frame-Options") == "DENY"
    csp = index_res.headers.get("Content-Security-Policy") or ""
    assert "script-src 'self'" in csp and "'unsafe-inline'" not in csp.split("style-src")[0]
    html_txt = index_res.get_data(as_text=True)
    assert "<script>" not in html_txt
    assert c.get("/static/js/theme-init.js").status_code == 200

    monkeypatch.setattr(config, "LOGIN_RATE_LIMIT_MAX", 4)
    flask_app.reset_login_rate_limiter()
    for i in range(4):
        r_fail = c.post("/api/login", json={"username": f"olmayan_kullanici_{i}", "password": "x"})
        assert r_fail.status_code == 401
    r_limited = c.post("/api/login", json={"username": "admin", "password": "AdminTest123"})
    assert r_limited.status_code == 429
    assert int(r_limited.headers.get("Retry-After", "0")) >= 1


def test_its_catalog_gtin_name_lookup(env):
    c = env["client"]
    at = env["admin_token"]
    _, yt = _create_user_and_login(c, at, "its_cat_yetkili", "yetkili")
    _, st = _create_user_and_login(c, at, "its_cat_sayimci", "sayimci")

    # 1) RBAC: sayimci erişemez (403)
    assert c.post("/api/its/lookup-gtins", headers=_auth(st), json={"gtins": []}).status_code == 403

    # 2) Geçersiz gövde ve boş liste kontrolleri
    assert c.post("/api/its/lookup-gtins", headers=_auth(yt), json={"gtins": "08699546010012"}).status_code == 400
    empty_res = c.post("/api/its/lookup-gtins", headers=_auth(yt), json={"gtins": []})
    assert empty_res.status_code == 200
    assert empty_res.get_json()["names"] == {}

    # 3) Kataloga ana barkod ve alternatif barkodlu ilaç ekle
    gtin14 = _make_gtin14("0869954608801")
    ean13 = gtin14[1:]
    alt_gtin14 = _make_gtin14("0869954608802")
    missing_gtin14 = _make_gtin14("0869954608899")

    prod_res = c.post(
        "/api/products",
        headers=_auth(yt),
        json={
            "barcode": gtin14,
            "name": "KATALOG TEST ILAC 500MG",
            "kind": "ilac",
            "alt_barcode": alt_gtin14,
        },
    )
    assert prod_res.status_code == 201

    # 4) 14 hane, 13 hane (başında 0 yok) ve alternatif barkod ile isim çözümleme
    lk = c.post(
        "/api/its/lookup-gtins",
        headers=_auth(yt),
        json={"gtins": [gtin14, ean13, alt_gtin14, missing_gtin14]},
    )
    assert lk.status_code == 200
    names = lk.get_json()["names"]
    assert names[gtin14] == "KATALOG TEST ILAC 500MG"
    assert names[ean13] == "KATALOG TEST ILAC 500MG"
    assert names[alt_gtin14] == "KATALOG TEST ILAC 500MG"
    assert missing_gtin14 not in names

    # 5) İTS ön yüzünde otomatik lookup ve tablo başlığı mevcut olmalı
    its_js = c.get("/static/js/views/its.js").get_data(as_text=True)
    assert "/api/its/lookup-gtins" in its_js
    assert "Ürün Adı / GTIN" in its_js


def test_scan_and_live_items_excel_export_and_login_ui(env):
    c = env["client"]
    at = env["admin_token"]
    y_id, yt = _create_user_and_login(c, at, "exp_yetkili", "yetkili")
    s_id, st = _create_user_and_login(c, at, "exp_sayimci", "sayimci")

    sid = c.post(
        "/api/sessions",
        headers=_auth(at),
        json={"name": "Okuma Excel Aktarım Testi", "pharmacy_id": env["pharmacy_id"]},
    ).get_json()["id"]

    g_drug = _make_gtin14("0869954607701")
    ean_prod = "869954607702" + str(gs1.check_digit("869954607702"))
    g_other = _make_gtin14("0869954607703")

    assert c.post(
        "/api/products",
        headers=_auth(yt),
        json={"barcode": g_drug, "name": "EXCEL TEST ILAC", "kind": "ilac"},
    ).status_code == 201
    assert c.post(
        "/api/products",
        headers=_auth(yt),
        json={"barcode": ean_prod, "name": "EXCEL TEST URUN", "kind": "urun"},
    ).status_code == 201

    assert c.post(
        f"/api/sessions/{sid}/scan",
        headers=_auth(st),
        json={"raw": f"01{g_drug}21SNEXP001{gs1.GS}1729123110LOTEXP", "area": "A-1"},
    ).get_json()["status"] == "saved"
    assert c.post(
        f"/api/sessions/{sid}/scan",
        headers=_auth(st),
        json={"raw": ean_prod, "qty": 5, "area": "A-1"},
    ).get_json()["status"] == "saved"
    assert c.post(
        f"/api/sessions/{sid}/scan",
        headers=_auth(yt),
        json={"raw": f"01{g_other}21SNEXP002{gs1.GS}1729123110LOTEXP2", "area": "B-2"},
    ).get_json()["status"] == "saved"

    # 1) Sayımcı mine=0 veya başka user_id gönderse dahi yalnızca kendi 2 kaydını Excel'e aktarabilmeli
    s_exp = c.get(f"/api/sessions/{sid}/items/export?mine=0&user_id={y_id}", headers=_auth(st))
    assert s_exp.status_code == 200
    assert "spreadsheetml.sheet" in (s_exp.headers.get("Content-Type") or "")
    wb_s = load_workbook(io.BytesIO(s_exp.data))
    assert wb_s.sheetnames == ["Okutulan Ürünler", "Ürün Bazlı Özet"]
    ws_s = wb_s["Okutulan Ürünler"]
    s_rows = list(ws_s.iter_rows(min_row=2, values_only=True))
    assert len(s_rows) == 2
    assert {r[2] for r in s_rows} == {g_drug, ean_prod.zfill(14)}
    assert any("<GS>" in str(r[11] or "") for r in s_rows)
    sum_s = list(wb_s["Ürün Bazlı Özet"].iter_rows(min_row=2, values_only=True))
    assert len(sum_s) == 2
    assert sum(int(r[4]) for r in sum_s) == 6

    # 2) Yetkili tüm oturum okutmalarını ve filtreli sonuçları Excel'e aktarabilmeli
    y_all = c.get(f"/api/sessions/{sid}/items/export", headers=_auth(yt))
    assert y_all.status_code == 200
    wb_y = load_workbook(io.BytesIO(y_all.data))
    assert len(list(wb_y["Okutulan Ürünler"].iter_rows(min_row=2, values_only=True))) == 3

    y_drug = c.get(f"/api/sessions/{sid}/items/export?kind=ilac", headers=_auth(yt))
    wb_drug = load_workbook(io.BytesIO(y_drug.data))
    drug_rows = list(wb_drug["Okutulan Ürünler"].iter_rows(min_row=2, values_only=True))
    assert len(drug_rows) == 2
    assert all(r[4] == "İlaç" for r in drug_rows)

    y_user = c.get(f"/api/sessions/{sid}/items/export?user_id={s_id}", headers=_auth(yt))
    wb_user = load_workbook(io.BytesIO(y_user.data))
    assert len(list(wb_user["Okutulan Ürünler"].iter_rows(min_row=2, values_only=True))) == 2

    # 3) Sayım Ekranı & Canlı Takip arayüzlerinde Excel'e Aktar butonları yer almalı
    scan_js = c.get("/static/js/views/scan.js").get_data(as_text=True)
    live_js = c.get("/static/js/views/live.js").get_data(as_text=True)
    assert "items-export-excel" in scan_js and "/items/export" in scan_js
    assert "live-export-excel" in live_js and "/items/export" in live_js

    # 4) Giriş ekranı yeni tasarım doğrulaması (telefon numarası yok, CSP uyumlu)
    html = c.get("/").get_data(as_text=True)
    assert "Eczane stok sayımında" in html
    assert "Sisteme Giriş" in html
    assert "Karekod 2D Desteği" in html
    assert "0850" not in html
    assert "304 22 00" not in html
    assert "<script>" not in html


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


def test_fmt_date_tr():
    from datetime import date, datetime
    from common import fmt_date_tr

    assert fmt_date_tr("") == ""
    assert fmt_date_tr(None) == ""
    assert fmt_date_tr("2026-11-28") == "28.11.2026"
    assert fmt_date_tr("2026-11-28 14:30:05") == "28.11.2026 14:30:05"
    assert fmt_date_tr("2026-11-28 14:30") == "28.11.2026 14:30"
    assert fmt_date_tr(date(2026, 11, 28)) == "28.11.2026"
    assert fmt_date_tr(datetime(2026, 11, 28, 9, 5, 1)) == "28.11.2026 09:05:01"


def test_health_and_db_indexes(env):
    c = env["client"]
    res = c.get("/api/health")
    assert res.status_code == 200
    body = res.get_json()
    assert body["ok"] is True
    assert body["status"] == "ok"
    assert body["db"] == "ok"
    assert isinstance(body["uptime_sec"], int) and body["uptime_sec"] >= 0
    assert body["server_time"]

    expected_indexes = {
        "ix_products_name",
        "ix_products_kind",
        "ix_product_barcodes_key",
        "ix_count_session_del_created",
        "ix_count_created_del",
        "ix_audit_created",
    }
    with db.get_conn() as conn:
        rows = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='index'"
        ).fetchall()
        found = {r["name"] for r in rows}
    assert expected_indexes.issubset(found)


def test_delete_user_and_backup_and_audit_search(env):
    c = env["client"]
    t = env["admin_token"]

    # Create a counter user
    u_res = c.post(
        "/api/users",
        headers=_auth(t),
        json={"username": "sayici_sil", "password": "Sayici123!", "role": "sayimci", "full_name": "Silinecek Sayıcı"},
    )
    assert u_res.status_code == 201
    uid = u_res.get_json()["id"]

    # Login as counter to test non-admin RBAC on delete endpoints
    l_res = c.post("/api/login", json={"username": "sayici_sil", "password": "Sayici123!"}).get_json()
    assert l_res["ok"] is True
    u_token = l_res["token"]
    ch_u = c.post(
        "/api/me/password",
        headers=_auth(u_token),
        json={"old_password": "Sayici123!", "new_password": "Sayici456!"},
    )
    assert ch_u.status_code == 200

    assert c.delete(f"/api/users/{uid}", headers=_auth(u_token)).status_code == 403
    assert c.delete("/api/backups/sayim_20260101_000000.db", headers=_auth(u_token)).status_code == 403

    # Self-delete guard for admin
    me = c.get("/api/me", headers=_auth(t)).get_json()
    admin_id = me["user"]["id"]
    assert c.delete(f"/api/users/{admin_id}", headers=_auth(t)).status_code == 400

    # User with references cannot be deleted (409)
    s_res = c.post(
        "/api/sessions",
        headers=_auth(t),
        json={"pharmacy_id": env["pharmacy_id"], "name": "Silme Engel Oturumu", "users": [uid]},
    )
    assert s_res.status_code == 201
    sid = s_res.get_json()["id"]
    assert c.delete(f"/api/users/{uid}", headers=_auth(t)).status_code == 409

    # Create an unreferenced user and delete cleanly (200), missing user (404)
    u2_res = c.post(
        "/api/users",
        headers=_auth(t),
        json={"username": "temiz_sil", "password": "Temiz123!", "role": "sayimci", "full_name": "Temiz Kullanıcı"},
    )
    assert u2_res.status_code == 201
    uid2 = u2_res.get_json()["id"]
    del_ok = c.delete(f"/api/users/{uid2}", headers=_auth(t))
    assert del_ok.status_code == 200
    assert del_ok.get_json()["deleted"] == "temiz_sil"
    assert c.delete(f"/api/users/{uid2}", headers=_auth(t)).status_code == 404

    # Backup delete: invalid filename -> 400, missing -> 404, existing -> 200
    assert c.delete("/api/backups/bad_name.txt", headers=_auth(t)).status_code == 400
    assert c.delete("/api/backups/sayim_20990101_000000.db", headers=_auth(t)).status_code == 404
    bk_cr = c.post("/api/backups", headers=_auth(t))
    assert bk_cr.status_code == 201
    bk_name = bk_cr.get_json()["backup"]["filename"]
    bk_del = c.delete(f"/api/backups/{bk_name}", headers=_auth(t))
    assert bk_del.status_code == 200
    assert bk_del.get_json()["deleted"] == bk_name
    assert c.delete(f"/api/backups/{bk_name}", headers=_auth(t)).status_code == 404

    # Server-side audit filtering by q and action
    audit_q = c.get("/api/audit?q=temiz_sil", headers=_auth(t))
    assert audit_q.status_code == 200
    items_q = audit_q.get_json()["items"]
    assert any("temiz_sil" in (it.get("detail") or "") for it in items_q)

    audit_act = c.get("/api/audit?action=yedek_silindi", headers=_auth(t))
    assert audit_act.status_code == 200
    items_act = audit_act.get_json()["items"]
    assert len(items_act) >= 1
    assert all(it["action"] == "yedek_silindi" for it in items_act)

    # Clean up session created in this test
    assert c.delete(f"/api/sessions/{sid}", headers=_auth(t)).status_code == 200


def test_report_expiry_analysis_and_fefo_export(env):
    from datetime import date, timedelta
    from openpyxl import load_workbook

    c, t = env["client"], env["admin_token"]
    s_res = c.post(
        "/api/sessions",
        headers=_auth(t),
        json={"pharmacy_id": env["pharmacy_id"], "name": "Miat ve FEFO Test"},
    )
    assert s_res.status_code == 201
    sid = s_res.get_json()["id"]

    gtin_multi = "08699546010011"
    gtin_single = "08699546010028"
    for bc, name, price in [
        (gtin_multi, "Çoklu Lot İlaç", 100.0),
        (gtin_single, "Tek Lot İlaç", 50.0),
    ]:
        r = c.post(
            "/api/products",
            headers=_auth(t),
            json={"barcode": bc, "name": name, "kind": "ilac", "company": "Test Pharma", "grp": "Antibiyotik", "price": price},
        )
        assert r.status_code in (200, 201), r.get_json()

    today = date.today()
    exp_past = (today - timedelta(days=15)).strftime("%y%m%d")
    exp_near = (today + timedelta(days=45)).strftime("%y%m%d")
    exp_far = (today + timedelta(days=420)).strftime("%y%m%d")

    scans = [
        (f"01{gtin_multi}21SER001\x1d17{exp_near}10LOTB", "Raf-B"),
        (f"01{gtin_multi}21SER002\x1d17{exp_past}10LOTA", "Raf-A"),
        (f"01{gtin_single}21SER003\x1d17{exp_far}10LOTC", "Raf-C"),
    ]
    for raw_code, area in scans:
        sc = c.post(
            f"/api/sessions/{sid}/scan",
            headers=_auth(t),
            json={"raw": raw_code, "area": area},
        )
        assert sc.status_code == 200 and sc.get_json()["ok"] is True, sc.get_json()

    res = c.get(f"/api/sessions/{sid}/report/expiry-analysis", headers=_auth(t))
    assert res.status_code == 200
    data = res.get_json()
    assert data["ok"] is True
    assert data["summary"]["total_units"] == 3
    assert data["summary"]["multi_lot_products"] == 1
    assert data["summary"]["total_value"] == 250.0

    b_map = {b["code"]: b for b in data["buckets"]}
    assert b_map["expired"]["units"] == 1
    assert b_map["d31_90"]["units"] == 1
    assert b_map["m12_plus"]["units"] == 1
    assert len(data["monthly"]) >= 2

    # FEFO order: earliest expiry first (LOTA before LOTB)
    multi_entry = next(p for p in data["fefo_products"] if p["key"] == gtin_multi)
    assert multi_entry["lot_count"] == 2
    assert multi_entry["lots"][0]["lot"] == "LOTA"
    assert multi_entry["lots"][0]["fefo_order"] == 1
    assert multi_entry["lots"][1]["lot"] == "LOTB"
    assert multi_entry["lots"][1]["fefo_order"] == 2

    # only_multi_lot filter returns only gtin_multi
    res_m = c.get(f"/api/sessions/{sid}/report/expiry-analysis?only_multi_lot=1", headers=_auth(t))
    assert res_m.status_code == 200
    fefo_only = res_m.get_json()["fefo_products"]
    assert len(fefo_only) == 1
    assert fefo_only[0]["key"] == gtin_multi

    # Excel export check
    xl = c.get(f"/api/sessions/{sid}/report/export-expiry-analysis", headers=_auth(t))
    assert xl.status_code == 200
    wb = load_workbook(io.BytesIO(xl.data))
    assert wb.sheetnames == ["SKT Yaşlandırma", "Aylık Miat Takvimi", "FEFO Çoklu LOT"]
    assert wb["FEFO Çoklu LOT"].max_row == 4  # header + 3 lot rows


def test_report_operations_and_catalog_gaps_export(env):
    from openpyxl import load_workbook

    c, t = env["client"], env["admin_token"]
    s_res = c.post(
        "/api/sessions",
        headers=_auth(t),
        json={"pharmacy_id": env["pharmacy_id"], "name": "Operasyon ve Katalog Test"},
    )
    assert s_res.status_code == 201
    sid = s_res.get_json()["id"]

    # Complete product
    r_full = c.post(
        "/api/products",
        headers=_auth(t),
        json={"barcode": "8690001110001", "name": "Tam Ürün", "kind": "urun", "company": "Tam Firma", "grp": "Dermokozmetik", "price": 75.0},
    )
    assert r_full.status_code in (200, 201), r_full.get_json()
    k_full = r_full.get_json()["product"]["key"]
    # Partial product (missing company & price)
    r_part = c.post(
        "/api/products",
        headers=_auth(t),
        json={"barcode": "8690001110002", "name": "Eksik Ürün", "kind": "urun", "grp": "OTC"},
    )
    assert r_part.status_code in (200, 201), r_part.get_json()
    k_part = r_part.get_json()["product"]["key"]

    sc1 = c.post(f"/api/sessions/{sid}/scan", headers=_auth(t), json={"raw": "8690001110001", "qty": 3, "area": "Raf-1"})
    assert sc1.status_code == 200 and sc1.get_json()["ok"] is True, sc1.get_json()
    sc2 = c.post(f"/api/sessions/{sid}/scan", headers=_auth(t), json={"raw": "8690001110002", "qty": 2, "area": "Raf-2"})
    assert sc2.status_code == 200 and sc2.get_json()["ok"] is True, sc2.get_json()
    sc3 = c.post(f"/api/sessions/{sid}/scan", headers=_auth(t), json={"raw": "8690001119999", "qty": 4, "area": "Raf-3"})
    assert sc3.status_code == 200 and sc3.get_json()["ok"] is True, sc3.get_json()
    k_uncat = sc3.get_json()["item"]["key"]
    sc_del = c.post(f"/api/sessions/{sid}/scan", headers=_auth(t), json={"raw": "8690001110001", "qty": 1, "area": "Raf-1"})
    assert sc_del.status_code == 200 and sc_del.get_json()["ok"] is True, sc_del.get_json()
    del_id = sc_del.get_json()["item"]["id"]
    assert c.delete(f"/api/sessions/{sid}/items/{del_id}", headers=_auth(t)).status_code == 200

    res = c.get(f"/api/sessions/{sid}/report/operations", headers=_auth(t))
    assert res.status_code == 200
    data = res.get_json()
    assert data["ok"] is True
    assert data["summary"]["total_scans"] == 3
    assert data["summary"]["total_units"] == 9
    assert data["summary"]["deleted_scans"] == 1
    assert data["summary"]["active_users"] == 1
    assert data["summary"]["incomplete_catalog_count"] == 2
    assert data["summary"]["missing_name_count"] == 1
    assert data["summary"]["missing_company_count"] == 2
    assert data["summary"]["missing_group_count"] == 1
    assert data["summary"]["missing_price_count"] == 2

    assert len(data["users"]) == 1
    assert data["users"][0]["deleted_scans"] == 1
    assert "Raf-1" in data["users"][0]["areas"]
    assert len(data["hourly"]) >= 1

    gap_map = {g["key"]: g for g in data["catalog_gaps"]}
    assert k_full not in gap_map
    assert "Ürün Adı" in gap_map[k_uncat]["missing_fields"]
    assert "Fiyat" in gap_map[k_uncat]["missing_fields"]
    assert gap_map[k_part]["in_catalog"] is True
    assert "Firma" in gap_map[k_part]["missing_fields"]
    assert "Fiyat" in gap_map[k_part]["missing_fields"]

    # Excel export check
    xl = c.get(f"/api/sessions/{sid}/report/export-operations", headers=_auth(t))
    assert xl.status_code == 200
    wb = load_workbook(io.BytesIO(xl.data))
    assert wb.sheetnames == ["Sayımcı Performansı", "Saatlik Yoğunluk", "Eksik Katalog"]
    assert wb["Eksik Katalog"].max_row == 3  # header + 2 gap rows


def test_even_hours_scheduled_backup_and_google_drive_sync(env, tmp_path):
    from datetime import datetime

    from services.system_service import next_scheduled_backup_at

    c = env["client"]
    at = env["admin_token"]
    _, yt = _create_user_and_login(c, at, "sync_yetkili", "yetkili")

    drive_dir = tmp_path / "GoogleDrive" / "SayimYedekleri"

    # RBAC: sadece admin erişebilir
    assert c.get("/api/backups/sync-status", headers=_auth(yt)).status_code == 403
    assert c.post("/api/backups/sync-test", headers=_auth(yt), json={"backup_sync_dir": str(drive_dir)}).status_code == 403

    # Boş yol testinde 400
    assert c.post("/api/backups/sync-test", headers=_auth(at), json={"backup_sync_dir": ""}).status_code == 400

    # Geçerli Google Drive klasörü testi klasörü oluşturur ve yazılabilir olduğunu doğrular
    test_res = c.post("/api/backups/sync-test", headers=_auth(at), json={"backup_sync_dir": str(drive_dir)})
    assert test_res.status_code == 200 and test_res.get_json()["writable"] is True

    # Ayarları çift saatler + Google Drive klasörü + 2 adet saklama olarak kaydet
    upd = c.patch(
        "/api/settings",
        headers=_auth(at),
        json={
            "auto_backup_mode": "even_hours",
            "backup_sync_dir": str(drive_dir),
            "backup_sync_keep": 2,
        },
    )
    assert upd.status_code == 200
    sdata = upd.get_json()["settings"]
    assert sdata["auto_backup_mode"] == "even_hours"
    assert sdata["backup_sync_dir"] == str(drive_dir)
    assert sdata["backup_sync_keep"] == 2

    # Tek saatte (21:15) çift saat zamanlaması yedek almamalı
    odd_dt = datetime(2026, 11, 30, 21, 15, 0)
    assert flask_app.run_scheduled_backup_if_due(now_dt=odd_dt) is None
    assert next_scheduled_backup_at(now_dt=odd_dt) == "2026-11-30 22:00:00"

    # Çift saatte (22:00:10) yedek almalı ve Google Drive klasörüne kopyalamalı
    even_1 = datetime(2026, 11, 30, 22, 0, 10)
    res1 = flask_app.run_scheduled_backup_if_due(now_dt=even_1)
    assert res1 is not None and res1["integrity_ok"] is True
    assert res1["sync"]["enabled"] is True and res1["sync"]["synced"] is True
    assert os.path.isfile(os.path.join(drive_dir, res1["filename"]))

    # Aynı çift saat diliminde (22:45) ikinci kez yedek almamalı
    assert flask_app.run_scheduled_backup_if_due(now_dt=datetime(2026, 11, 30, 22, 45, 0)) is None

    # Sonraki çift saatlerde (00:00 ve 02:00) yeni yedekler almalı; Drive'da en fazla 2 yedek kalmalı
    res2 = flask_app.run_scheduled_backup_if_due(now_dt=datetime(2026, 12, 1, 0, 0, 15))
    res3 = flask_app.run_scheduled_backup_if_due(now_dt=datetime(2026, 12, 1, 2, 0, 15))
    assert res2 is not None and res2["sync"]["synced"] is True
    assert res3 is not None and res3["sync"]["synced"] is True

    drive_files = sorted(f for f in os.listdir(drive_dir) if f.endswith(".db"))
    assert len(drive_files) == 2
    assert res1["filename"] not in drive_files
    assert res2["filename"] in drive_files and res3["filename"] in drive_files

    # Senkron durum uç noktası doğru sayıyı ve yazılabilirliği dönmeli
    status_res = c.get("/api/backups/sync-status", headers=_auth(at))
    assert status_res.status_code == 200
    st = status_res.get_json()["sync"]
    assert st["enabled"] is True
    assert st["dir_writable"] is True
    assert st["synced_count"] == 2
    assert st["latest_synced"]["filename"] == res3["filename"]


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




