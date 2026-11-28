import re
import sqlite3

from flask import Blueprint, g, request

import db
from common import err, login_required, ok

bp = Blueprint("pharmacies", __name__, url_prefix="/api/pharmacies")

_GLN_RE = re.compile(r"^\d{13}$")

_SELECT = (
    "SELECT p.*, "
    "(SELECT COUNT(*) FROM count_sessions s WHERE s.pharmacy_id = p.id) AS sessions_count, "
    "(SELECT COUNT(*) FROM count_sessions s WHERE s.pharmacy_id = p.id AND s.status = 'acik') AS open_sessions_count, "
    "(SELECT COUNT(*) FROM stock_imports si WHERE si.pharmacy_id = p.id) AS imports_count "
    "FROM pharmacies p "
)


def _pharmacy_dict(r):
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


def _clean_text(data, key, existing=None):
    if key in data:
        val = data.get(key)
        return "" if val is None else str(val).strip()
    if existing is not None:
        return (existing[key] or "").strip()
    return ""


def _validate(data, existing=None):
    name = _clean_text(data, "name", existing)
    district = _clean_text(data, "district", existing)
    pharmacist_name = _clean_text(data, "pharmacist_name", existing)
    phone = _clean_text(data, "phone", existing)
    gln = _clean_text(data, "gln", existing).replace(" ", "")
    address = _clean_text(data, "address", existing)
    note = _clean_text(data, "note", existing)

    if len(name) < 2 or len(name) > 120:
        raise ValueError("Eczane adı 2-120 karakter arasında olmalıdır")
    if len(district) < 2 or len(district) > 80:
        raise ValueError("Semt bilgisi 2-80 karakter arasında olmalıdır")
    if len(pharmacist_name) < 2 or len(pharmacist_name) > 100:
        raise ValueError("Eczacı adı soyadı 2-100 karakter arasında olmalıdır")
    if len(phone) < 7 or len(phone) > 30 or len(re.sub(r"\D", "", phone)) < 7:
        raise ValueError("Geçerli bir telefon numarası girin (en az 7 rakam)")
    if gln and not _GLN_RE.match(gln):
        raise ValueError("GLN numarası 13 rakamdan oluşmalıdır")
    if len(address) > 300:
        raise ValueError("Adres en fazla 300 karakter olabilir")
    if len(note) > 300:
        raise ValueError("Not en fazla 300 karakter olabilir")

    active_raw = data.get("active", existing["active"] if existing is not None else 1)
    active = int(bool(active_raw))

    return {
        "name": name,
        "district": district,
        "pharmacist_name": pharmacist_name,
        "phone": phone,
        "gln": gln or None,
        "address": address or None,
        "note": note or None,
        "active": active,
    }


@bp.get("")
@login_required("admin", "yetkili")
def list_pharmacies():
    q = (request.args.get("q") or "").strip()
    only_active = request.args.get("active") in ("1", "true")
    where, params = [], []
    if only_active:
        where.append("p.active = 1")
    if q:
        like = f"%{q}%"
        where.append(
            "(p.name LIKE ? OR p.district LIKE ? OR p.pharmacist_name LIKE ? "
            "OR p.phone LIKE ? OR COALESCE(p.gln, '') LIKE ?)"
        )
        params.extend([like] * 5)
    w_sql = ("WHERE " + " AND ".join(where)) if where else ""
    with db.get_conn() as conn:
        rows = conn.execute(
            _SELECT + w_sql + " ORDER BY p.active DESC, p.name COLLATE NOCASE ASC",
            params,
        ).fetchall()
    return ok(pharmacies=[_pharmacy_dict(r) for r in rows])


@bp.post("")
@login_required("admin", "yetkili")
def create_pharmacy():
    data = request.get_json(silent=True) or {}
    try:
        vals = _validate(data)
    except ValueError as e:
        return err(str(e), 400)

    with db.get_conn() as conn:
        if vals["gln"] and conn.execute("SELECT 1 FROM pharmacies WHERE gln=?", (vals["gln"],)).fetchone():
            return err("Bu GLN numarası başka bir eczanede kayıtlı", 409)
        try:
            cur = conn.execute(
                "INSERT INTO pharmacies(name, district, pharmacist_name, phone, gln, address, note, active, created_by) "
                "VALUES (?,?,?,?,?,?,?,?,?)",
                (
                    vals["name"],
                    vals["district"],
                    vals["pharmacist_name"],
                    vals["phone"],
                    vals["gln"],
                    vals["address"],
                    vals["note"],
                    vals["active"],
                    g.user["id"],
                ),
            )
        except sqlite3.IntegrityError:
            return err("Bu GLN numarası başka bir eczanede kayıtlı", 409)
        pid = cur.lastrowid
        db.audit(conn, g.user["id"], "eczane_eklendi", f"#{pid} {vals['name']} ({vals['district']})")
        row = conn.execute(_SELECT + "WHERE p.id=?", (pid,)).fetchone()
    return ok(id=pid, pharmacy=_pharmacy_dict(row)), 201


@bp.patch("/<int:pid>")
@login_required("admin", "yetkili")
def update_pharmacy(pid):
    data = request.get_json(silent=True) or {}
    with db.get_conn() as conn:
        existing = conn.execute("SELECT * FROM pharmacies WHERE id=?", (pid,)).fetchone()
        if not existing:
            return err("Eczane bulunamadı", 404)
        try:
            vals = _validate(data, existing=existing)
        except ValueError as e:
            return err(str(e), 400)

        if vals["gln"] and conn.execute(
            "SELECT 1 FROM pharmacies WHERE gln=? AND id<>?", (vals["gln"], pid)
        ).fetchone():
            return err("Bu GLN numarası başka bir eczanede kayıtlı", 409)
        try:
            conn.execute(
                "UPDATE pharmacies SET name=?, district=?, pharmacist_name=?, phone=?, "
                "gln=?, address=?, note=?, active=? WHERE id=?",
                (
                    vals["name"],
                    vals["district"],
                    vals["pharmacist_name"],
                    vals["phone"],
                    vals["gln"],
                    vals["address"],
                    vals["note"],
                    vals["active"],
                    pid,
                ),
            )
        except sqlite3.IntegrityError:
            return err("Bu GLN numarası başka bir eczanede kayıtlı", 409)
        db.audit(
            conn,
            g.user["id"],
            "eczane_guncellendi",
            f"#{pid} {vals['name']} aktif={vals['active']}",
        )
        row = conn.execute(_SELECT + "WHERE p.id=?", (pid,)).fetchone()
    return ok(pharmacy=_pharmacy_dict(row))


@bp.delete("/<int:pid>")
@login_required("admin")
def delete_pharmacy(pid):
    with db.get_conn() as conn:
        existing = conn.execute("SELECT id, name FROM pharmacies WHERE id=?", (pid,)).fetchone()
        if not existing:
            return err("Eczane bulunamadı", 404)
        if conn.execute("SELECT 1 FROM count_sessions WHERE pharmacy_id=? LIMIT 1", (pid,)).fetchone() or \
           conn.execute("SELECT 1 FROM stock_imports WHERE pharmacy_id=? LIMIT 1", (pid,)).fetchone():
            return err(
                "Bu eczaneye bağlı sayım oturumu veya stok kaydı bulunduğu için silinemez; pasife alabilirsiniz",
                409,
            )
        conn.execute("DELETE FROM pharmacies WHERE id=?", (pid,))
        db.audit(conn, g.user["id"], "eczane_silindi", f"#{pid} {existing['name']}")
    return ok()
