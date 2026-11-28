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

