import io

from openpyxl import Workbook, load_workbook

import app as flask_app
import config
import db
import gs1
from tests.api_helpers import _auth, _create_user_and_login, _make_gtin14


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


def test_gs1_edge_cases_cold_chain_and_percent_config(env, tmp_path):
    import configparser
    from services.product_service import _parse_cold_chain

    gtin = _make_gtin14("0869954607701")
    # Son öğe AI 21 olduğunda GS yok uyarısı üretilmemeli
    r_last_21 = gs1.parse_scan(f"01{gtin}1728123121SN9988")
    assert r_last_21.ok is True
    assert r_last_21.serial == "SN9988"
    assert r_last_21.expiry == "2028-12-31"
    assert not any("Ayırıcı (GS)" in w for w in r_last_21.warnings)

    # Parantez içeren seri korunmalı
    r_paren = gs1.parse_scan(f"(01){gtin}(21)AB(1)CD")
    assert r_paren.ok is True
    assert r_paren.serial == "AB(1)CD"

    # 4 haneli AI (7003) desteklenmeli
    r_4ai = gs1.parse_scan(f"01{gtin}\x1d70032812311200\x1d21SER4AI")
    assert r_4ai.ok is True
    assert r_4ai.serial == "SER4AI"

    # + / - soğuk zincir değerleri doğru yorumlanmalı
    assert _parse_cold_chain("+") == 1
    assert _parse_cold_chain("-") == 0

    # % karakteri içeren ayar yazımı ve ConfigParser(interpolation=None) okuması çökmemeli
    sync_dir = str(tmp_path / "100%yedek")
    updated = config.update_settings({"backup_sync_dir": sync_dir})
    assert updated["backup_sync_dir"] == sync_dir
    parser = configparser.ConfigParser(interpolation=None)
    parser.read(config.CONFIG_FILE, encoding="utf-8")
    assert parser.get("sayim", "backup_sync_dir") == sync_dir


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


def test_concurrent_sqlite_scans_without_lock_errors(env):
    from concurrent.futures import ThreadPoolExecutor

    c, at = env["client"], env["admin_token"]
    sr = c.post("/api/sessions", headers=_auth(at), json={"name": "Eşzamanlı Sayım", "pharmacy_id": env["pharmacy_id"]})
    assert sr.status_code == 201
    sid = sr.get_json()["id"]

    gtin = _make_gtin14("0869954605501")

    def _scan_worker(idx: int):
        res = flask_app.app.test_client().post(
            f"/api/sessions/{sid}/scan",
            headers=_auth(at),
            json={"raw": f"01{gtin}21CONC{idx:04d}\x1d17291231", "qty": 1},
        )
        return res.status_code, res.get_json()

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(_scan_worker, range(12)))

    assert all(code == 200 and body["ok"] is True for code, body in results)
