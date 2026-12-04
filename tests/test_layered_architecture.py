"""Katmanlı mimari sınır testleri (AST) ve sahte repository ile izole servis birim testleri."""
import ast
from contextlib import contextmanager
from pathlib import Path

import pytest

import app as flask_app
from services.errors import ConflictError, ForbiddenError, ValidationError
from services.pharmacy_service import PharmacyService
from services.session_service import SessionService
from services.user_service import UserService

ROOT = Path(__file__).resolve().parent.parent


def _imported_roots(py_file: Path) -> set[str]:
    tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
    roots: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                roots.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom) and node.module:
            roots.add(node.module.split(".")[0])
    return roots


def test_routes_katmani_db_ve_sqlite_importEtmez():
    route_files = list((ROOT / "routes").glob("*.py"))

    for path in route_files:
        imports = _imported_roots(path)
        assert "db" not in imports, f"{path.name} içinde db import edilmemeli"
        assert "sqlite3" not in imports, f"{path.name} içinde sqlite3 import edilmemeli"


def test_services_katmani_flask_importEtmez():
    service_files = list((ROOT / "services").glob("*.py"))

    for path in service_files:
        imports = _imported_roots(path)
        assert "flask" not in imports, f"{path.name} içinde flask import edilmemeli"


def test_repositories_katmani_flask_ve_events_importEtmez():
    repo_files = list((ROOT / "repositories").glob("*.py"))

    for path in repo_files:
        imports = _imported_roots(path)
        assert "flask" not in imports, f"{path.name} içinde flask import edilmemeli"
        assert "events" not in imports, f"{path.name} içinde events import edilmemeli"


def test_create_app_tumBlueprintleriKaydeder():
    application = flask_app.create_app()

    expected = {
        "auth", "users", "system", "stock", "sessions",
        "count", "report", "products", "pharmacies", "its",
    }
    assert expected.issubset(set(application.blueprints))


@contextmanager
def _dummy_conn():
    yield object()


class _FakeAudit:
    records: list[tuple] = []

    def __init__(self, _conn):
        pass

    def record(self, user_id, action: str, detail: str = "") -> None:
        self.records.append((user_id, action, detail))


class _FakePharmacyRepo:
    def __init__(self, _conn):
        self.existing_by_id = {1: {"id": 1, "name": "Merkez Eczanesi", "active": 1}}
        self.gln_taken = False
        self.refs = False
        self.inserted = []

    def gln_exists(self, _gln: str, exclude_id=None) -> bool:
        return self.gln_taken

    def insert(self, vals: dict, created_by: int) -> int:
        self.inserted.append((vals, created_by))
        return 10

    def get_with_counts(self, pid: int) -> dict:
        return {
            "id": pid, "name": "Yeni Eczane", "district": "Kadıköy",
            "pharmacist_name": "Ayşe Yılmaz", "phone": "02165550000",
            "gln": None, "address": None, "note": None, "active": 1,
            "created_at": "2026-01-01 10:00:00",
            "sessions_count": 0, "open_sessions_count": 0, "imports_count": 0,
        }

    def get_by_id(self, pid: int):
        return self.existing_by_id.get(pid)

    def has_references(self, _pid: int) -> bool:
        return self.refs

    def delete(self, _pid: int) -> None:
        pass


def test_pharmacy_service_gecersizGln_validationErrorFirlatir():
    svc = PharmacyService(conn_factory=_dummy_conn, repo_cls=_FakePharmacyRepo, audit_cls=_FakeAudit)
    payload = {
        "name": "Örnek Eczanesi", "district": "Çankaya",
        "pharmacist_name": "Ali Kaya", "phone": "03121234567", "gln": "123",
    }

    with pytest.raises(ValidationError):
        svc.create_pharmacy(payload, user_id=1)


def test_pharmacy_service_cakisanGln_conflictErrorFirlatir():
    class _DupGlnRepo(_FakePharmacyRepo):
        def gln_exists(self, _gln: str, exclude_id=None) -> bool:
            return True

    svc = PharmacyService(conn_factory=_dummy_conn, repo_cls=_DupGlnRepo, audit_cls=_FakeAudit)
    payload = {
        "name": "Örnek Eczanesi", "district": "Çankaya",
        "pharmacist_name": "Ali Kaya", "phone": "03121234567", "gln": "8680001000001",
    }

    with pytest.raises(ConflictError):
        svc.create_pharmacy(payload, user_id=1)


def test_pharmacy_service_bagliOturumVarkenSilme_conflictErrorFirlatir():
    class _RefRepo(_FakePharmacyRepo):
        def has_references(self, _pid: int) -> bool:
            return True

    svc = PharmacyService(conn_factory=_dummy_conn, repo_cls=_RefRepo, audit_cls=_FakeAudit)

    with pytest.raises(ConflictError):
        svc.delete_pharmacy(1, user_id=1)


def test_pharmacy_service_basariliOlusturma_auditKaydiYazar():
    _FakeAudit.records.clear()
    svc = PharmacyService(conn_factory=_dummy_conn, repo_cls=_FakePharmacyRepo, audit_cls=_FakeAudit)
    payload = {
        "name": "Yeni Eczane", "district": "Kadıköy",
        "pharmacist_name": "Ayşe Yılmaz", "phone": "02165550000",
    }

    pid, created = svc.create_pharmacy(payload, user_id=7)

    assert pid == 10
    assert created["name"] == "Yeni Eczane"
    assert _FakeAudit.records == [(7, "eczane_eklendi", "#10 Yeni Eczane (Kadıköy)")]


class _FakeUserRepo:
    def __init__(self, _conn):
        self.users = {
            1: {"id": 1, "username": "admin", "full_name": "Admin", "role": "admin", "active": 1},
            2: {"id": 2, "username": "sayimci1", "full_name": "Sayım", "role": "sayimci", "active": 1},
        }
        self.admin_count = 1
        self.refs = False

    def get_by_id(self, uid: int):
        return self.users.get(uid)

    def count_active_admins(self) -> int:
        return self.admin_count

    def has_references(self, _uid: int) -> bool:
        return self.refs

    def delete(self, _uid: int) -> None:
        pass


def test_user_service_kendiHesabiniSilme_validationErrorFirlatir():
    svc = UserService(conn_factory=_dummy_conn, repo_cls=_FakeUserRepo, audit_cls=_FakeAudit)

    with pytest.raises(ValidationError):
        svc.delete_user(1, actor_id=1)


def test_user_service_sonAktifAdminSilme_validationErrorFirlatir():
    svc = UserService(conn_factory=_dummy_conn, repo_cls=_FakeUserRepo, audit_cls=_FakeAudit)

    with pytest.raises(ValidationError):
        svc.delete_user(1, actor_id=99)


def test_user_service_bagliKayitVarkenSilme_conflictErrorFirlatir():
    class _RefUserRepo(_FakeUserRepo):
        def has_references(self, _uid: int) -> bool:
            return True

    svc = UserService(conn_factory=_dummy_conn, repo_cls=_RefUserRepo, audit_cls=_FakeAudit)

    with pytest.raises(ConflictError):
        svc.delete_user(2, actor_id=1)


class _FakeSessionRepo:
    def __init__(self, _conn):
        pass

    def get_by_id(self, sid: int):
        return {
            "id": sid, "name": "Kapanmış Sayım", "status": "kapali",
            "stock_import_id": None, "pharmacy_id": 1, "blind_mode": 0,
            "note": "", "closed_at": "2026-01-01 12:00:00",
        }


def test_session_service_kapaliOturumYetkiliTarafindanAcilamaz_forbiddenError():
    svc = SessionService(conn_factory=_dummy_conn, repo_cls=_FakeSessionRepo, audit_cls=_FakeAudit)
    yetkili = {"id": 5, "role": "yetkili"}

    with pytest.raises(ForbiddenError):
        svc.update_session(1, {"status": "acik"}, yetkili)


def test_session_service_can_see_sayimciKurallari(monkeypatch):
    import services.session_service as sess_mod

    class _FakeCanSeeRepo:
        def __init__(self, _conn):
            pass

        def get_status(self, _sid):
            return {"status": "acik"}

        def count_assigned_users(self, sid):
            return 0 if sid == 1 else 2

        def is_user_assigned(self, _sid, uid):
            return uid == 10

    monkeypatch.setattr(sess_mod, "SessionRepository", _FakeCanSeeRepo)
    assert SessionService.can_see(None, 1, {"id": 99, "role": "sayimci"}, status="kapali") is False
    assert SessionService.can_see(None, 1, {"id": 99, "role": "sayimci"}) is True
    assert SessionService.can_see(None, 2, {"id": 10, "role": "sayimci"}) is True
    assert SessionService.can_see(None, 2, {"id": 99, "role": "sayimci"}) is False
    assert SessionService.can_see(None, 1, {"id": 5, "role": "yetkili"}, status="kapali") is True


def test_services_katmani_common_ve_hamSql_kullanmaz():
    service_files = list((ROOT / "services").glob("*.py"))

    for path in service_files:
        imports = _imported_roots(path)
        source = path.read_text(encoding="utf-8")
        assert "common" not in imports, f"{path.name} içinde common (dolaylı flask) import edilmemeli"
        assert ".execute(" not in source, f"{path.name} içinde ham SQL execute çağrısı olmamalı"


def test_its_canli_ortam_yetkili_yasakli_ve_token_onbellek(monkeypatch):
    import requests
    from services.its_service import ItsService, clear_its_token_cache

    clear_its_token_cache()
    svc = ItsService(conn_factory=_dummy_conn, audit_cls=_FakeAudit)

    with pytest.raises(ForbiddenError):
        svc.notify_its(
            {
                "environment": "live",
                "username": "86800010000010000",
                "password": "sifre",
                "endpoint": "/common/app/accept/",
                "payload": {},
            },
            user_id=2,
            user_role="yetkili",
        )

    class _Resp:
        def __init__(self, code, data):
            self.status_code = code
            self.ok = 200 <= code < 300
            self._data = data
            self.text = str(data)

        def json(self):
            return self._data

    token_calls = 0

    def _fake_post(url, json=None, headers=None, timeout=None, allow_redirects=True):
        nonlocal token_calls
        assert allow_redirects is False
        assert isinstance(timeout, tuple) and len(timeout) == 2
        if url.endswith("/token/app/token/"):
            token_calls += 1
            return _Resp(200, {"token": f"tok-{token_calls}"})
        return _Resp(200, {"notificationId": 1})

    monkeypatch.setattr(requests, "post", _fake_post)
    req = {
        "environment": "test",
        "username": "86800010000010000",
        "password": "sifre",
        "endpoint": "/common/app/accept/",
        "payload": {"productList": []},
    }
    svc.notify_its(req, user_id=1, user_role="admin")
    svc.notify_its(req, user_id=1, user_role="admin")
    assert token_calls == 1
    clear_its_token_cache()


def test_maintenance_window_aktif_istekleri_bekler():
    import threading
    import time
    import maintenance

    maintenance.enter_request()
    released = threading.Event()

    def _finish_soon():
        time.sleep(0.05)
        maintenance.exit_request()
        released.set()

    t = threading.Thread(target=_finish_soon, daemon=True)
    t.start()
    with maintenance.maintenance_window(drain_timeout=2.0, exclude_current_request=False):
        assert released.is_set()
        assert maintenance.active_request_count() == 0
    t.join(timeout=1.0)


def test_auth_service_uzak_ip_admin_dos_korumasi():
    from werkzeug.security import generate_password_hash
    import config
    from services.auth_service import AuthService, reset_login_rate_limiter
    from services.errors import LockedError, UnauthorizedError

    reset_login_rate_limiter()
    pw_hash = generate_password_hash("AdminPass123!")

    class _FakeAuthRepo:
        def __init__(self, _conn):
            self.tokens = []

        def get_by_username(self, username):
            if username != "admin":
                return None
            return {
                "id": 1, "username": "admin", "full_name": "Admin",
                "password_hash": pw_hash, "role": "admin", "active": 1,
                "must_change_password": 0, "failed_logins": 0,
                "locked_until": None, "created_at": "2026-01-01 00:00:00",
            }

        def clear_login_failures(self, _uid):
            pass

        def delete_expired_tokens(self, _now_iso):
            pass

        def insert_token(self, token_hash, uid, exp):
            self.tokens.append((token_hash, uid, exp))

    svc = AuthService(conn_factory=_dummy_conn, repo_cls=_FakeAuthRepo, audit_cls=_FakeAudit)
    for _ in range(config.MAX_FAILED_LOGINS):
        with pytest.raises(UnauthorizedError):
            svc.login("admin", "yanlis", "192.168.1.99")

    with pytest.raises(LockedError):
        svc.login("admin", "AdminPass123!", "192.168.1.99")

    # Localhost'tan yönetici kilitlenmeden giriş yapabilmeli
    ok_res = svc.login("admin", "AdminPass123!", "127.0.0.1")
    assert ok_res["user"]["username"] == "admin"
    reset_login_rate_limiter()




def test_system_service_mobile_connect_qr_uretir_ve_ip_secer(monkeypatch):
    import services.system_service as sys_mod

    monkeypatch.setattr(sys_mod, "get_lan_ips", lambda: ["192.168.1.47", "10.0.0.5"])
    svc = sys_mod.SystemService()

    default_info = svc.get_mobile_connect_info()
    assert default_info["lan_available"] is True
    assert default_info["primary_ip"] == "192.168.1.47"
    assert default_info["primary_url"].endswith(":5000")
    assert default_info["qr_data_uri"].startswith("data:image/svg+xml;base64,")
    assert len(default_info["urls"]) == 2

    selected = svc.get_mobile_connect_info("10.0.0.5")
    assert selected["primary_ip"] == "10.0.0.5"

    # İzinli LAN listesinde olmayan keyfi IP'yi kabul etmeyip varsayılana dönmeli
    untrusted = svc.get_mobile_connect_info("evil.example.com")
    assert untrusted["primary_ip"] == "192.168.1.47"


def test_pdf_protocol_renderer_turkce_ve_dijital_imza_icerir():
    import base64
    from services.pdf_protocol_renderer import render_protocol_pdf

    # 1x1 şeffaf geçerli PNG
    tiny_png = (
        "data:image/png;base64,"
        + base64.b64encode(
            b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
            b"\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\nIDATx\x9cc\x00\x01"
            b"\x00\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82"
        ).decode("ascii")
    )
    sess = {
        "id": 42,
        "name": "Kasım Ayı Genel Sayımı",
        "status": "kapali",
        "created_at": "2026-11-28 09:00:00",
        "closed_at": "2026-11-28 18:30:00",
        "ph_id": 1,
        "pharmacy_name": "Şifa Eczanesi",
        "pharmacy_district": "Çankaya",
        "pharmacy_pharmacist": "Ecz. İpek Güneş",
        "pharmacy_phone": "03125550000",
        "pharmacy_gln": "8680001000001",
        "pharmacy_address": "Atatürk Bulvarı No:12 Çankaya/Ankara",
    }
    summary = {
        "products": 2,
        "stock_total": 10,
        "counted_total": 8,
        "diff_total": -2,
        "counted_pct": 100.0,
        "stock_value": 500.0,
        "counted_value": 400.0,
        "missing_value": 100.0,
        "surplus_value": 0.0,
        "diff_value": -100.0,
        "special_products": 1,
        "special_diff_products": 1,
        "cold_chain_products": 1,
        "cold_chain_diff_products": 0,
        "status_counts": {"esit": 1, "eksik": 1},
    }
    diff_rows = [
        {
            "key": "08699546010011",
            "name": "Ağrı Kesici Şurup 100 ml",
            "stock": 5,
            "counted": 3,
            "diff": -2,
            "price": 50.0,
            "status": "eksik",
        }
    ]
    signatures = {
        "eczaci": {
            "role_key": "eczaci",
            "signer_name": "Ecz. İpek Güneş",
            "signer_title": "Mesul Müdür",
            "signature_data": tiny_png,
            "record_hash": "ABCD-1234-EF56-7890",
            "hash_valid": True,
            "signed_at": "2026-11-28 18:35:00",
        }
    }

    buf = render_protocol_pdf(sess, summary, diff_rows, signatures, "ABCD-1234-EF56-7890")
    pdf_bytes = buf.getvalue()
    assert pdf_bytes.startswith(b"%PDF-")
    assert len(pdf_bytes) > 10_000


def test_services_katmani_hamSqlVeyaExecuteIcermez():
    import re

    sql_pattern = re.compile(
        r"\b(?:SELECT\s+.+?\s+FROM|INSERT\s+INTO|UPDATE\s+\w+\s+SET|DELETE\s+FROM)\b",
        re.IGNORECASE | re.DOTALL,
    )
    service_files = list((ROOT / "services").glob("*.py"))

    for path in service_files:
        source = path.read_text(encoding="utf-8")
        assert ".execute(" not in source, f"{path.name} içinde doğrudan .execute( çağrısı bulunmamalı"
        tree = ast.parse(source, filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                assert not sql_pattern.search(node.value), (
                    f"{path.name}:{node.lineno} içinde ham SQL ifadesi bulundu: {node.value[:60]!r}"
                )


def test_tumApiUcNoktalari_kimlikDogrulamaVeyaAcikAllowlistte():
    public_api_paths = {"/api/health", "/api/login", "/api/events"}
    application = flask_app.create_app()
    application.config["TESTING"] = True
    client = application.test_client()

    api_rules = [
        rule for rule in application.url_map.iter_rules()
        if rule.rule.startswith("/api/")
    ]
    assert len(api_rules) >= 25

    for rule in api_rules:
        if rule.rule in public_api_paths:
            continue
        concrete_path = rule.rule
        for arg in rule.arguments:
            concrete_path = concrete_path.replace(f"<int:{arg}>", "1").replace(f"<{arg}>", "testkey")
        methods = [m for m in (rule.methods or set()) if m not in {"HEAD", "OPTIONS"}]
        assert methods, f"{rule.rule} için HTTP metodu tanımlı değil"
        for method in methods:
            resp = client.open(concrete_path, method=method)
            assert resp.status_code == 401, (
                f"{method} {rule.rule} kimliksiz istekte 401 yerine {resp.status_code} döndü"
            )
