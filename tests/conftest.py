"""Paylaşılan pytest fixture'ları ve test hızlandırma yardımcıları."""
import functools
import sys
from pathlib import Path

import pytest
from werkzeug import security as werkzeug_security

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

_REAL_GENERATE_PASSWORD_HASH = werkzeug_security.generate_password_hash


@pytest.fixture(autouse=True)
def _fast_test_password_hashing(monkeypatch):
    """Üretim koduna dokunmadan yalnızca pytest sürecinde parola özetlemeyi hızlandırır."""
    import db
    import services.auth_service as auth_service
    import services.user_service as user_service

    @functools.wraps(_REAL_GENERATE_PASSWORD_HASH)
    def _fast_hash(password: str, method: str = "pbkdf2:sha256:1000", salt_length: int = 8) -> str:
        return _REAL_GENERATE_PASSWORD_HASH(password, method="pbkdf2:sha256:1000", salt_length=salt_length)

    monkeypatch.setattr(werkzeug_security, "generate_password_hash", _fast_hash)
    monkeypatch.setattr(db, "generate_password_hash", _fast_hash)
    monkeypatch.setattr(auth_service, "generate_password_hash", _fast_hash)
    monkeypatch.setattr(user_service, "generate_password_hash", _fast_hash)


@pytest.fixture()
def env(tmp_path, monkeypatch, capsys):
    """İzole geçici veritabanı, yönetici hesabı ve örnek eczane ile Flask test istemcisi hazırlar."""
    import app as flask_app
    import config
    import db
    from services.barcode_lookup_service import reset_lookup_cache
    from tests.api_helpers import _auth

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
    reset_lookup_cache()
    monkeypatch.setattr(config, "EXPIRED_POLICY", "uyar")
    monkeypatch.setattr(config, "EXPIRY_WARN_DAYS", 90)
    monkeypatch.setattr(config, "MAX_QTY_PER_SCAN", 999)
    monkeypatch.setattr(config, "UNDO_WINDOW_MINUTES", 30)
    monkeypatch.setattr(config, "DIFF_TOLERANCE_QTY", 0)
    monkeypatch.setattr(config, "DIFF_TOLERANCE_PCT", 0.0)
    monkeypatch.setattr(config, "STOCK_DUP_POLICY", "topla")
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
            "phone": "0312 444 00 11",
            "gln": "8680001000001",
            "address": "Atatürk Bulvarı No:10",
        },
    )
    assert ph.status_code == 201
    client.delete_cookie("sayim_session")
    client.delete_cookie("sayim_csrf")

    return {
        "client": client,
        "admin_token": r["token"],
        "pharmacy_id": ph.get_json()["id"],
        "tmp_path": tmp_path,
        "initial_admin_pwd": admin_pwd,
    }
