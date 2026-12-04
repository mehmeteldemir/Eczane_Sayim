

import db
import gs1
from tests.api_helpers import _auth, _create_user_and_login, _make_gtin14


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

    def fake_post(url, json=None, headers=None, timeout=None, allow_redirects=True):
        assert allow_redirects is False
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
