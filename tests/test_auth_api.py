

import app as flask_app
import config
import db
from tests.api_helpers import _auth, _create_user_and_login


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


def test_httponly_cookie_oturum_ve_cikis_cerezleri_temizler(env):
    c = flask_app.app.test_client()
    login_resp = c.post("/api/login", json={"username": "admin", "password": "AdminTest123"})
    assert login_resp.status_code == 200

    set_cookies = login_resp.headers.getlist("Set-Cookie")
    sess_header = next((h for h in set_cookies if h.startswith(f"{config.SESSION_COOKIE_NAME}=")), "")
    csrf_header = next((h for h in set_cookies if h.startswith(f"{config.CSRF_COOKIE_NAME}=")), "")
    assert "HttpOnly" in sess_header
    assert "SameSite=Lax" in sess_header
    assert csrf_header and "HttpOnly" not in csrf_header

    me_resp = c.get("/api/me")
    assert me_resp.status_code == 200
    assert me_resp.get_json()["user"]["username"] == "admin"

    csrf_cookie = c.get_cookie(config.CSRF_COOKIE_NAME)
    assert csrf_cookie is not None
    logout_no_csrf = c.post("/api/logout")
    assert logout_no_csrf.status_code == 403

    logout_ok = c.post("/api/logout", headers={config.CSRF_HEADER_NAME: csrf_cookie.value})
    assert logout_ok.status_code == 200
    assert c.get("/api/me").status_code == 401


def test_cerez_oturumda_csrf_eksik_veya_hataliysa_403_dogruysa_200_doner(env):
    c = flask_app.app.test_client()
    r = c.post("/api/login", json={"username": "admin", "password": "AdminTest123"})
    assert r.status_code == 200
    csrf_val = c.get_cookie(config.CSRF_COOKIE_NAME).value

    no_csrf = c.post(
        "/api/pharmacies",
        json={
            "name": "CSRF Test Eczanesi",
            "district": "Kadıköy",
            "pharmacist_name": "Ecz. Selin Ak",
            "phone": "0216 000 00 00",
        },
    )
    assert no_csrf.status_code == 403

    wrong_csrf = c.post(
        "/api/pharmacies",
        headers={config.CSRF_HEADER_NAME: "yanlis-csrf-degeri"},
        json={
            "name": "CSRF Test Eczanesi",
            "district": "Kadıköy",
            "pharmacist_name": "Ecz. Selin Ak",
            "phone": "0216 000 00 00",
        },
    )
    assert wrong_csrf.status_code == 403

    valid_csrf = c.post(
        "/api/pharmacies",
        headers={config.CSRF_HEADER_NAME: csrf_val},
        json={
            "name": "CSRF Test Eczanesi",
            "district": "Kadıköy",
            "pharmacist_name": "Ecz. Selin Ak",
            "phone": "0216 000 00 00",
        },
    )
    assert valid_csrf.status_code == 201


def test_bearer_basligi_csrf_basligi_olmadan_calismaya_devam_eder(env):
    c = flask_app.app.test_client()
    login_resp = c.post("/api/login", json={"username": "admin", "password": "AdminTest123"})
    token = login_resp.get_json()["token"]

    # Çerez varken dahi açık Bearer başlığı CSRF gerektirmemeli (geriye dönük API uyumluluğu)
    resp = c.post(
        "/api/pharmacies",
        headers=_auth(token),
        json={
            "name": "Bearer Test Eczanesi",
            "district": "Beşiktaş",
            "pharmacist_name": "Ecz. Caner Öz",
            "phone": "0212 111 22 33",
        },
    )
    assert resp.status_code == 201


def test_sse_events_httponly_cerezle_baglanir_ve_url_token_reddeder(env):
    c = flask_app.app.test_client()
    login_resp = c.post("/api/login", json={"username": "admin", "password": "AdminTest123"})
    token = login_resp.get_json()["token"]

    # URL ?token=... parametresi çerez olsa bile reddedilmeli
    bad = c.get(f"/api/events?token={token}&once=1")
    assert bad.status_code == 401

    # HttpOnly sayim_session çerezi ile doğrudan tek seferlik SSE akışı çalışmalı
    good = c.get("/api/events?once=1")
    assert good.status_code == 200
    assert "event: connected" in good.get_data(as_text=True)
