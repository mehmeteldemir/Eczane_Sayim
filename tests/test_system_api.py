import io
import os
import sqlite3

from openpyxl import Workbook, load_workbook

import app as flask_app
import config
import db
import gs1
from tests.api_helpers import _auth, _create_user_and_login, _make_gtin14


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


def test_auto_backup_on_close_and_safe_restore(env):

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


def test_security_headers_hsts_cache_control_ve_export_items_formul_korumasi(env, monkeypatch):
    c, at = env["client"], env["admin_token"]
    monkeypatch.setattr(config, "HTTPS_ENABLED", True)

    health = c.get("/api/health")
    assert health.status_code == 200
    assert "max-age=" in health.headers.get("Strict-Transport-Security", "")
    assert "no-store" in health.headers.get("Cache-Control", "")

    # UNC ve uygulama içi yol reddedilmeli
    assert c.post("/api/backups/sync-test", headers=_auth(at), json={"backup_sync_dir": r"\\127.0.0.1\c$"}).status_code == 400
    assert c.patch("/api/settings", headers=_auth(at), json={"backup_sync_dir": os.path.join(config.BASE_DIR, "static")}).status_code == 400

    # export_items_excel formül enjeksiyonunu string olarak sabitlemeli
    sr = c.post("/api/sessions", headers=_auth(at), json={"name": "Formül Güvenlik", "pharmacy_id": env["pharmacy_id"]})
    sid = sr.get_json()["id"]
    sc = c.post(f"/api/sessions/{sid}/scan", headers=_auth(at), json={"raw": "=1+1", "qty": 1, "area": "+RAF"})
    assert sc.status_code == 200 and sc.get_json()["ok"] is True

    exp = c.get(f"/api/sessions/{sid}/items/export", headers=_auth(at))
    assert exp.status_code == 200
    wb = load_workbook(io.BytesIO(exp.data))
    ws = wb["Okutulan Ürünler"]
    assert ws.cell(2, 3).data_type in ("s", "inlineStr")
    assert ws.cell(2, 10).data_type in ("s", "inlineStr")
