"""Eczane yönetimi iş kuralları."""
import re
import sqlite3

import db
from repositories.audit_repository import AuditRepository
from repositories.pharmacy_repository import PharmacyRepository
from services.errors import ConflictError, NotFoundError, ValidationError

_GLN_RE = re.compile(r"^\d{13}$")


def _pharmacy_dict(r) -> dict:
    return {
        "id": r["id"],
        "name": r["name"],
        "district": r["district"],
        "pharmacist_name": r["pharmacist_name"],
        "phone": r["phone"],
        "gln": r["gln"] or "",
        "address": r["address"] or "",
        "note": r["note"] or "",
        "active": bool(r["active"]),
        "created_at": r["created_at"],
        "sessions_count": r["sessions_count"],
        "open_sessions_count": r["open_sessions_count"],
        "imports_count": r["imports_count"],
    }


def _clean_text(data: dict, key: str, existing=None) -> str:
    if key in data:
        val = data.get(key)
        return "" if val is None else str(val).strip()
    if existing is not None:
        return (existing[key] or "").strip()
    return ""


def _validate(data: dict, existing=None) -> dict:
    name = _clean_text(data, "name", existing)
    district = _clean_text(data, "district", existing)
    pharmacist_name = _clean_text(data, "pharmacist_name", existing)
    phone = _clean_text(data, "phone", existing)
    gln = _clean_text(data, "gln", existing).replace(" ", "")
    address = _clean_text(data, "address", existing)
    note = _clean_text(data, "note", existing)

    if len(name) < 2 or len(name) > 120:
        raise ValidationError("Eczane adı 2-120 karakter arasında olmalıdır")
    if len(district) < 2 or len(district) > 80:
        raise ValidationError("Semt bilgisi 2-80 karakter arasında olmalıdır")
    if len(pharmacist_name) < 2 or len(pharmacist_name) > 100:
        raise ValidationError("Eczacı adı soyadı 2-100 karakter arasında olmalıdır")
    if len(phone) < 7 or len(phone) > 30 or len(re.sub(r"\D", "", phone)) < 7:
        raise ValidationError("Geçerli bir telefon numarası girin (en az 7 rakam)")
    if gln and not _GLN_RE.match(gln):
        raise ValidationError("GLN numarası 13 rakamdan oluşmalıdır")
    if len(address) > 300:
        raise ValidationError("Adres en fazla 300 karakter olabilir")
    if len(note) > 300:
        raise ValidationError("Not en fazla 300 karakter olabilir")

    active_raw = data.get("active", existing["active"] if existing is not None else 1)
    return {
        "name": name,
        "district": district,
        "pharmacist_name": pharmacist_name,
        "phone": phone,
        "gln": gln or None,
        "address": address or None,
        "note": note or None,
        "active": int(bool(active_raw)),
    }


class PharmacyService:
    """Eczane listeleme, ekleme, güncelleme ve silme iş kurallarını yürütür."""

    def __init__(
        self,
        conn_factory=None,
        repo_cls=PharmacyRepository,
        audit_cls=AuditRepository,
    ):
        self._conn_factory = conn_factory
        self._repo_cls = repo_cls
        self._audit_cls = audit_cls

    def _conn(self):
        return self._conn_factory() if self._conn_factory is not None else db.get_conn()

    def list_pharmacies(self, q: str = "", only_active: bool = False) -> list[dict]:
        """Filtrelenmiş eczane listesini döner."""
        with self._conn() as conn:
            repo = self._repo_cls(conn)
            rows = repo.list_filtered(q.strip(), only_active)
        return [_pharmacy_dict(r) for r in rows]

    def create_pharmacy(self, data: dict, user_id: int) -> tuple[int, dict]:
        """Doğrulama yapıp yeni eczane kaydı oluşturur."""
        vals = _validate(data)
        with self._conn() as conn:
            repo = self._repo_cls(conn)
            if vals["gln"] and repo.gln_exists(vals["gln"]):
                raise ConflictError("Bu GLN numarası başka bir eczanede kayıtlı")
            try:
                pid = repo.insert(vals, user_id)
            except sqlite3.IntegrityError:
                raise ConflictError("Bu GLN numarası başka bir eczanede kayıtlı")
            self._audit_cls(conn).record(
                user_id, "eczane_eklendi", f"#{pid} {vals['name']} ({vals['district']})"
            )
            row = repo.get_with_counts(pid)
        return pid, _pharmacy_dict(row)

    def update_pharmacy(self, pid: int, data: dict, user_id: int) -> dict:
        """Mevcut eczane kaydını günceller."""
        with self._conn() as conn:
            repo = self._repo_cls(conn)
            existing = repo.get_by_id(pid)
            if not existing:
                raise NotFoundError("Eczane bulunamadı")
            vals = _validate(data, existing=existing)
            if vals["gln"] and repo.gln_exists(vals["gln"], exclude_id=pid):
                raise ConflictError("Bu GLN numarası başka bir eczanede kayıtlı")
            try:
                repo.update(pid, vals)
            except sqlite3.IntegrityError:
                raise ConflictError("Bu GLN numarası başka bir eczanede kayıtlı")
            self._audit_cls(conn).record(
                user_id,
                "eczane_guncellendi",
                f"#{pid} {vals['name']} aktif={vals['active']}",
            )
            row = repo.get_with_counts(pid)
        return _pharmacy_dict(row)

    def delete_pharmacy(self, pid: int, user_id: int) -> None:
        """Bağlı kaydı yoksa eczaneyi siler."""
        with self._conn() as conn:
            repo = self._repo_cls(conn)
            existing = repo.get_by_id(pid)
            if not existing:
                raise NotFoundError("Eczane bulunamadı")
            if repo.has_references(pid):
                raise ConflictError(
                    "Bu eczaneye bağlı sayım oturumu veya stok kaydı bulunduğu için silinemez; pasife alabilirsiniz"
                )
            repo.delete(pid)
            self._audit_cls(conn).record(user_id, "eczane_silindi", f"#{pid} {existing['name']}")
