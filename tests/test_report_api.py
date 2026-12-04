import io

from openpyxl import Workbook, load_workbook

import config
import gs1
from tests.api_helpers import _auth, _create_user_and_login, _make_gtin14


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


def test_pdf_export_special_report_and_corrupt_signature_png(env):
    import base64
    from PIL import Image

    c, at = env["client"], env["admin_token"]
    gtin = _make_gtin14("0869954609901")

    buf = io.BytesIO()
    Image.new("RGBA", (120, 40), (15, 23, 42, 255)).save(buf, format="PNG")
    valid_sig = "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")

    # Geçerli sihirli bayt + IHDR ancak bozuk gövdeli sahte PNG
    fake_png_bytes = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR" + (b"\x00" * 40)
    corrupt_sig = "data:image/png;base64," + base64.b64encode(fake_png_bytes).decode("ascii")

    pr = c.post(
        "/api/products",
        headers=_auth(at),
        json={"barcode": gtin, "name": "Özel İlaç Test", "kind": "ilac", "reg_type": "kirmizi", "price": 120.0},
    )
    assert pr.status_code == 201

    sr = c.post("/api/sessions", headers=_auth(at), json={"name": "PDF ve Special Test", "pharmacy_id": env["pharmacy_id"]})
    assert sr.status_code == 201
    sid = sr.get_json()["id"]

    sc = c.post(f"/api/sessions/{sid}/scan", headers=_auth(at), json={"raw": f"01{gtin}21SERI001\x1d17281231", "qty": 1})
    assert sc.status_code == 200 and sc.get_json()["ok"] is True

    # ?special=1 filtresi HTTP üzerinden 500 vermeden çalışmalı
    rep = c.get(f"/api/sessions/{sid}/report?special=1&limit=50", headers=_auth(at))
    assert rep.status_code == 200
    rep_json = rep.get_json()
    assert rep_json["ok"] is True
    assert rep_json["total"] == 1
    assert rep_json["rows"][0]["key"] == gtin

    # Bozuk PNG imza reddedilmeli
    bad_sig = c.post(
        f"/api/sessions/{sid}/signatures",
        headers=_auth(at),
        json={"role_key": "eczaci", "signer_name": "Ecz. Test", "signature_data": corrupt_sig},
    )
    assert bad_sig.status_code == 400

    # Geçerli PNG imza kaydedilmeli ve gerçek eczaneli PDF tutanak üretilmeli
    ok_sig = c.post(
        f"/api/sessions/{sid}/signatures",
        headers=_auth(at),
        json={"role_key": "eczaci", "signer_name": "Ecz. Mehmet Kaya", "signature_data": valid_sig},
    )
    assert ok_sig.status_code == 201

    pdf_resp = c.get(f"/api/sessions/{sid}/report/export-pdf", headers=_auth(at))
    assert pdf_resp.status_code == 200
    assert pdf_resp.mimetype == "application/pdf"
    assert pdf_resp.data.startswith(b"%PDF-")


def test_blind_mode_manual_add_detail_recount_and_merge_protection(env):
    c, at = env["client"], env["admin_token"]
    u1_id, u1_tok = _create_user_and_login(c, at, "kor_p1", "sayimci")
    u2_id, u2_tok = _create_user_and_login(c, at, "kor_p2", "sayimci")
    gtin = _make_gtin14("0869954608801")
    gtin2 = _make_gtin14("0869954608802")

    pr = c.post("/api/products", headers=_auth(at), json={"barcode": gtin, "name": "Kör Mod Test Ürün", "kind": "urun"})
    assert pr.status_code == 201

    wb = Workbook()
    ws = wb.active
    ws.append(["Barkod", "Ad", "Stok"])
    ws.append([gtin, "Kör Mod Test Ürün", 10])
    xbuf = io.BytesIO()
    wb.save(xbuf)
    xbuf.seek(0)
    up = c.post(
        "/api/stock/preview",
        headers=_auth(at),
        data={"file": (xbuf, "stok.xlsx")},
        content_type="multipart/form-data",
    ).get_json()
    assert up["ok"] is True
    imp = c.post(
        "/api/stock/import",
        headers=_auth(at),
        json={
            "file_id": up["file_id"],
            "name": "Kör Stok",
            "pharmacy_id": env["pharmacy_id"],
            "mapping": up["mapping"],
            "header_row": up["header_row"],
        },
    ).get_json()
    assert imp["ok"] is True

    sr = c.post(
        "/api/sessions",
        headers=_auth(at),
        json={
            "name": "Çift Kör Bütünlük",
            "pharmacy_id": env["pharmacy_id"],
            "stock_import_id": imp["import_id"],
            "blind_mode": True,
            "users": [
                {"id": u1_id, "area": "A1", "count_pass": 1},
                {"id": u2_id, "area": "A2", "count_pass": 2},
            ],
        },
    )
    assert sr.status_code == 201
    sid = sr.get_json()["id"]

    # 1. turda 5, 2. turda manuel ekleme ile 3 adet
    r1 = c.post(f"/api/sessions/{sid}/scan", headers=_auth(u1_tok), json={"raw": gtin, "qty": 5}).get_json()
    assert r1["ok"] is True
    r2 = c.post(
        f"/api/sessions/{sid}/manual-add",
        headers=_auth(u2_tok),
        json={"key": gtin2, "qty": 3, "count_pass": 2},
    ).get_json()
    assert r2["ok"] is True
    assert "stock_qty" not in r2["counted"]
    assert not any("stok listesinde yok" in w for w in r2["warnings"])

    r2_same = c.post(
        f"/api/sessions/{sid}/manual-add",
        headers=_auth(u2_tok),
        json={"key": gtin, "qty": 3, "count_pass": 2},
    ).get_json()
    assert r2_same["ok"] is True
    assert "product_total" not in r2_same["counted"]
    assert r2_same["counted"]["mine"] == 3
    assert r2_same["counted"]["count_pass"] == 2

    # Ürün detayı ve yeniden sayım görevi toplamı 8'e katlamamalı (1. tur = 5)
    det = c.get(f"/api/sessions/{sid}/report/product/{gtin}", headers=_auth(at)).get_json()
    assert det["product"]["counted"] == 5

    rc = c.post(f"/api/sessions/{sid}/recount-tasks", headers=_auth(at), json={"keys": [gtin]}).get_json()
    assert rc["tasks"][0]["live_counted"] == 5

    # Çift kör oturumlar birleştirilememeli
    target = c.post("/api/sessions", headers=_auth(at), json={"name": "Normal Hedef", "pharmacy_id": env["pharmacy_id"]}).get_json()
    m_res = c.post(
        f"/api/sessions/{target['id']}/merge",
        headers=_auth(at),
        json={"source_session_ids": [sid]},
    )
    assert m_res.status_code == 400
