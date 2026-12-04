"""Kullanıcı yönetimi iş kuralları."""
import re

from werkzeug.security import generate_password_hash

import db
from repositories.audit_repository import AuditRepository
from repositories.user_repository import UserRepository
from services.auth_service import password_error, public_user, temp_password
from services.domain_constants import VALID_ROLES
from services.errors import ConflictError, NotFoundError, ValidationError

ROLES = VALID_ROLES
USERNAME_RE = re.compile(r"^[a-z0-9._-]{3,32}$")


class UserService:
    """Kullanıcı listeleme, oluşturma, güncelleme ve silme iş kurallarını yürütür."""

    def __init__(self, conn_factory=None, repo_cls=UserRepository, audit_cls=AuditRepository):
        self._conn_factory = conn_factory
        self._repo_cls = repo_cls
        self._audit_cls = audit_cls

    def _conn(self):
        return self._conn_factory() if self._conn_factory is not None else db.get_conn()

    def list_users(self, caller_role: str) -> list[dict]:
        """Çağrı yapanın rolüne uygun kullanıcı listesini döner."""
        with self._conn() as conn:
            repo = self._repo_cls(conn)
            if caller_role == "yetkili":
                rows = repo.list_active_summary()
                return [
                    {
                        "id": r["id"],
                        "username": r["username"],
                        "full_name": r["full_name"],
                        "role": r["role"],
                        "active": bool(r["active"]),
                    }
                    for r in rows
                ]
            rows = repo.list_all()
            return [public_user(r) for r in rows]

    def create_user(self, data: dict, actor_id: int) -> dict:
        """Yeni kullanıcı oluşturur."""
        username = (data.get("username") or "").strip().lower()
        role = data.get("role") or "sayimci"
        if not USERNAME_RE.match(username):
            raise ValidationError("Kullanıcı adı 3-32 karakter; küçük harf, rakam, . _ - kullanılabilir")
        if role not in ROLES:
            raise ValidationError("Geçersiz rol")
        pwd = data.get("password") or temp_password()
        if (msg := password_error(pwd)):
            raise ValidationError(msg)
        with self._conn() as conn:
            repo = self._repo_cls(conn)
            if repo.username_exists(username):
                raise ConflictError("Bu kullanıcı adı zaten var")
            new_id = repo.insert(
                username,
                (data.get("full_name") or "").strip(),
                generate_password_hash(pwd),
                role,
            )
            self._audit_cls(conn).record(actor_id, "kullanici_eklendi", f"{username} ({role})")
        return {"id": new_id, "username": username, "temp_password": pwd}

    def update_user(self, uid: int, data: dict, actor_id: int) -> dict:
        """Kullanıcı bilgilerini, rolünü, kilidini veya şifresini günceller."""
        with self._conn() as conn:
            repo = self._repo_cls(conn)
            audit = self._audit_cls(conn)
            u = repo.get_by_id(uid)
            if not u:
                raise NotFoundError("Kullanıcı bulunamadı")

            new_role = data.get("role", u["role"])
            new_active = int(bool(data.get("active", u["active"])))
            if new_role not in ROLES:
                raise ValidationError("Geçersiz rol")

            losing_admin = (
                u["role"] == "admin"
                and u["active"]
                and (new_role != "admin" or not new_active)
            )
            if losing_admin:
                if uid == actor_id:
                    raise ValidationError("Kendi yönetici yetkinizi veya hesabınızı kapatamazsınız")
                if repo.count_active_admins() <= 1:
                    raise ValidationError("Son aktif yönetici değiştirilemez")

            full_name = (data.get("full_name", u["full_name"]) or "").strip()
            repo.update_basic(uid, full_name, new_role, new_active)

            result = {}
            kill_sessions = not new_active
            if data.get("reset_password"):
                pwd = temp_password()
                repo.reset_password_and_unlock(uid, generate_password_hash(pwd))
                result["temp_password"] = pwd
                kill_sessions = True
                audit.record(actor_id, "sifre_sifirlandi", u["username"])
            if data.get("unlock"):
                repo.clear_login_failures(uid)
            if kill_sessions:
                repo.delete_user_tokens(uid)
            audit.record(
                actor_id,
                "kullanici_guncellendi",
                f"{u['username']} rol={new_role} aktif={new_active}",
            )
        return result

    def delete_user(self, uid: int, actor_id: int) -> str:
        """Bağlı kaydı yoksa ve son yönetici değilse kullanıcıyı siler."""
        with self._conn() as conn:
            repo = self._repo_cls(conn)
            u = repo.get_by_id(uid)
            if not u:
                raise NotFoundError("Kullanıcı bulunamadı")
            if uid == actor_id:
                raise ValidationError("Kendi hesabınızı silemezsiniz")
            if u["role"] == "admin" and u["active"] and repo.count_active_admins() <= 1:
                raise ValidationError("Son aktif yönetici silinemez")
            if repo.has_references(uid):
                raise ConflictError(
                    "Bu kullanıcıya bağlı geçmiş sayım, oturum, stok veya eczane kaydı bulunduğu için silinemez; hesabını pasife alabilirsiniz"
                )
            repo.delete(uid)
            self._audit_cls(conn).record(actor_id, "kullanici_silindi", u["username"])
            return u["username"]
