from flask import Blueprint, g, request

import db
import events
from common import err, ok, login_required, now_str

bp = Blueprint("sessions", __name__, url_prefix="/api/sessions")
STATUSES = ("acik", "kilitli", "kapali")
ZONE_STATUSES = ("bekliyor", "sayiliyor", "tamamlandi")


def _zones_of(conn, sid):
    stats = {
        r["area"]: {"scans": r["scans"], "units": r["units"]}
        for r in conn.execute(
            "SELECT area, COUNT(*) AS scans, COALESCE(SUM(qty), 0) AS units "
            "FROM count_items WHERE session_id=? AND deleted=0 AND area IS NOT NULL AND area <> '' "
            "GROUP BY area",
            (sid,),
        )
    }
    rows = conn.execute(
        "SELECT sz.id, sz.name, sz.status, sz.completed_by, sz.completed_at, "
        "u.username AS completed_by_username, u.full_name AS completed_by_full_name "
        "FROM session_zones sz LEFT JOIN users u ON u.id = sz.completed_by "
        "WHERE sz.session_id=? ORDER BY sz.sort_order, sz.id",
        (sid,),
    ).fetchall()
    out = []
    for r in rows:
        st = stats.get(r["name"], {"scans": 0, "units": 0})
        comp_name = r["completed_by_full_name"] or r["completed_by_username"] or ""
        out.append({
            "id": r["id"],
            "name": r["name"],
            "status": r["status"],
            "scans": st["scans"],
            "units": st["units"],
            "completed_by": r["completed_by"],
            "completed_by_name": comp_name,
            "completed_at": r["completed_at"] or "",
        })
    return out


def _set_zones(conn, sid, zone_names):
    cleaned, seen = [], set()
    for raw in zone_names or []:
        name = str(raw or "").strip()[:40]
        if not name:
            continue
        cf = name.casefold()
        if cf in seen:
            continue
        seen.add(cf)
        cleaned.append(name)

    existing = conn.execute(
        "SELECT id, name FROM session_zones WHERE session_id=?", (sid,)
    ).fetchall()
    existing_cf = {r["name"].casefold(): r for r in existing}
    keep_ids = set()
    for idx, name in enumerate(cleaned):
        match = existing_cf.get(name.casefold())
        if match:
            keep_ids.add(match["id"])
            conn.execute(
                "UPDATE session_zones SET name=?, sort_order=? WHERE id=?",
                (name, idx, match["id"]),
            )
        else:
            cur = conn.execute(
                "INSERT INTO session_zones(session_id, name, sort_order) VALUES (?,?,?)",
                (sid, name, idx),
            )
            keep_ids.add(cur.lastrowid)
    for r in existing:
        if r["id"] not in keep_ids:
            conn.execute("DELETE FROM session_zones WHERE id=?", (r["id"],))


def _users_of(conn, sid):
    rows = conn.execute(
        "SELECT su.user_id AS id, u.username, u.full_name, su.area, su.count_pass "
        "FROM session_users su JOIN users u ON u.id = su.user_id "
        "WHERE su.session_id = ?", (sid,)).fetchall()
    return [dict(r) for r in rows]


def _session_dict(conn, r):
    return {"id": r["id"], "name": r["name"], "status": r["status"], "note": r["note"],
            "blind_mode": bool(r["blind_mode"]) if "blind_mode" in r.keys() else False,
            "stock_import_id": r["stock_import_id"], "stock_name": r["stock_name"],
            "pharmacy_id": r["pharmacy_id"], "pharmacy_name": r["pharmacy_name"],
            "pharmacy_district": r["pharmacy_district"], "pharmacy_pharmacist": r["pharmacy_pharmacist"],
            "pharmacy_phone": r["pharmacy_phone"], "pharmacy_gln": r["pharmacy_gln"] or "",
            "created_at": r["created_at"], "closed_at": r["closed_at"],
            "scans": r["scans"], "units": r["units"],
            "users": _users_of(conn, r["id"]),
            "zones": _zones_of(conn, r["id"])}


_SELECT = (
    "SELECT s.*, i.name AS stock_name, "
    "ph.name AS pharmacy_name, ph.district AS pharmacy_district, "
    "ph.pharmacist_name AS pharmacy_pharmacist, ph.phone AS pharmacy_phone, ph.gln AS pharmacy_gln, "
    "(SELECT COUNT(*) FROM count_items ci WHERE ci.session_id = s.id AND ci.deleted = 0) AS scans, "
    "(SELECT COALESCE(SUM(ci.qty), 0) FROM count_items ci WHERE ci.session_id = s.id AND ci.deleted = 0) AS units "
    "FROM count_sessions s "
    "LEFT JOIN stock_imports i ON i.id = s.stock_import_id "
    "LEFT JOIN pharmacies ph ON ph.id = s.pharmacy_id "
)


def _can_see(conn, sid, user, status=None):
    if user["role"] != "sayimci":
        return True
    if status is None:
        row = conn.execute("SELECT status FROM count_sessions WHERE id=?", (sid,)).fetchone()
        if not row:
            return False
        status = row["status"]
    if status == "kapali":
        return False
    assigned = conn.execute("SELECT COUNT(*) FROM session_users WHERE session_id=?",
                            (sid,)).fetchone()[0]
    if assigned == 0:
        return True
    return bool(conn.execute("SELECT 1 FROM session_users WHERE session_id=? AND user_id=?",
                             (sid, user["id"])).fetchone())


def _set_users(conn, sid, users):
    """users: [id, ...] veya [{'id':.., 'area':.., 'count_pass':1|2}, ...]. Eskiler silinip yenisi yazılır."""
    clean, seen = [], set()
    for u in users or []:
        uid = u.get("id") if isinstance(u, dict) else u
        area = (u.get("area") or "").strip() if isinstance(u, dict) else ""
        raw_pass = u.get("count_pass", 1) if isinstance(u, dict) else 1
        try:
            uid = int(uid)
        except (TypeError, ValueError):
            raise ValueError("Geçersiz kullanıcı kimliği")
        try:
            c_pass = int(raw_pass or 1)
        except (TypeError, ValueError):
            c_pass = 1
        if c_pass not in (1, 2):
            raise ValueError("Sayım turu 1 veya 2 olmalıdır")
        if uid in seen:
            continue
        row = conn.execute("SELECT active FROM users WHERE id=?", (uid,)).fetchone()
        if not row or not row["active"]:
            raise ValueError(f"Kullanıcı bulunamadı veya pasif (id={uid})")
        seen.add(uid)
        clean.append((sid, uid, area, c_pass))
    conn.execute("DELETE FROM session_users WHERE session_id=?", (sid,))
    conn.executemany("INSERT INTO session_users(session_id, user_id, area, count_pass) VALUES (?,?,?,?)", clean)


@bp.post("")
@login_required("admin", "yetkili")
def create_session():
    d = request.get_json(silent=True) or {}
    name = (d.get("name") or "").strip()
    if not name:
        return err("Oturum adı gerekli")
    raw_pid = d.get("pharmacy_id")
    if raw_pid in (None, "") or isinstance(raw_pid, bool):
        return err("Sayıma başlamak için bir eczane seçmelisiniz")
    try:
        pid = int(raw_pid)
    except (TypeError, ValueError):
        return err("Geçersiz eczane kimliği")

    imp = d.get("stock_import_id")
    blind_mode = 1 if d.get("blind_mode") in (True, 1, "1", "true", "evet") else 0
    with db.get_conn() as conn:
        ph = conn.execute("SELECT id, name, active FROM pharmacies WHERE id=?", (pid,)).fetchone()
        if not ph or not ph["active"]:
            return err("Seçilen aktif eczane bulunamadı", 404)
        if imp is not None and not conn.execute(
                "SELECT 1 FROM stock_imports WHERE id=?", (imp,)).fetchone():
            return err("Seçilen stok kaydı bulunamadı", 404)
        cur = conn.execute(
            "INSERT INTO count_sessions(name, stock_import_id, pharmacy_id, blind_mode, note, created_by) "
            "VALUES (?,?,?,?,?,?)",
            (name, imp, pid, blind_mode, (d.get("note") or "").strip(), g.user["id"]))
        sid = cur.lastrowid
        try:
            _set_users(conn, sid, d.get("users"))
        except ValueError as e:
            conn.rollback()
            return err(str(e))
        if "zones" in d:
            _set_zones(conn, sid, d.get("zones"))
        db.audit(conn, g.user["id"], "oturum_acildi", f"{name} (#{sid}, {ph['name']})")
    events.publish("session_created", session_id=sid)
    return ok(id=sid), 201


@bp.get("")
@login_required()
def list_sessions():
    pharmacy_id = request.args.get("pharmacy_id", type=int)
    with db.get_conn() as conn:
        if g.user["role"] == "sayimci":
            where = (
                "WHERE s.status <> 'kapali' AND s.pharmacy_id IS NOT NULL AND ("
                "NOT EXISTS (SELECT 1 FROM session_users WHERE session_id = s.id) "
                "OR EXISTS (SELECT 1 FROM session_users WHERE session_id = s.id AND user_id = ?))"
            )
            params = [g.user["id"]]
            if pharmacy_id:
                where += " AND s.pharmacy_id = ?"
                params.append(pharmacy_id)
            rows = conn.execute(_SELECT + where + " ORDER BY s.id DESC", params).fetchall()
        else:
            if pharmacy_id:
                rows = conn.execute(
                    _SELECT + "WHERE s.pharmacy_id = ? ORDER BY s.id DESC",
                    (pharmacy_id,),
                ).fetchall()
            else:
                rows = conn.execute(_SELECT + "ORDER BY s.id DESC").fetchall()
        return ok(sessions=[_session_dict(conn, r) for r in rows])


@bp.get("/<int:sid>")
@login_required()
def get_session(sid):
    with db.get_conn() as conn:
        r = conn.execute(_SELECT + "WHERE s.id = ?", (sid,)).fetchone()
        if not r or not _can_see(conn, sid, g.user, status=r["status"]):
            return err("Oturum bulunamadı", 404)
        return ok(session=_session_dict(conn, r))


@bp.delete("/<int:sid>")
@login_required("admin")
def delete_session(sid):
    with db.get_conn() as conn:
        s = conn.execute("SELECT id, name FROM count_sessions WHERE id=?", (sid,)).fetchone()
        if not s:
            return err("Oturum bulunamadı", 404)
        if conn.execute("SELECT 1 FROM count_items WHERE session_id=? AND deleted=0 LIMIT 1",
                        (sid,)).fetchone():
            return err("Okutma yapılmış oturum silinemez", 409)
        conn.execute("DELETE FROM count_sessions WHERE id=?", (sid,))
        db.audit(conn, g.user["id"], "oturum_silindi", f"{s['name']} (#{sid})")
    events.publish("session_deleted", session_id=sid)
    return ok()


@bp.patch("/<int:sid>")
@login_required("admin", "yetkili")
def update_session(sid):
    d = request.get_json(silent=True) or {}
    with db.get_conn() as conn:
        s = conn.execute("SELECT * FROM count_sessions WHERE id=?", (sid,)).fetchone()
        if not s:
            return err("Oturum bulunamadı", 404)

        status = d.get("status", s["status"])
        if status not in STATUSES:
            return err("Geçersiz durum")
        if s["status"] == "kapali" and status != "kapali" and g.user["role"] != "admin":
            return err("Kapanmış oturumu yalnızca yönetici yeniden açabilir", 403)

        if "stock_import_id" in d:
            raw_imp = d.get("stock_import_id")
            if raw_imp in (None, ""):
                imp = None
            elif isinstance(raw_imp, bool):
                return err("Geçersiz stok kaydı kimliği")
            else:
                try:
                    imp = int(raw_imp)
                except (TypeError, ValueError):
                    return err("Geçersiz stok kaydı kimliği")
        else:
            imp = s["stock_import_id"]

        if imp != s["stock_import_id"]:
            if imp is not None and not conn.execute(
                    "SELECT 1 FROM stock_imports WHERE id=?", (imp,)).fetchone():
                return err("Seçilen stok kaydı bulunamadı", 404)

        if "pharmacy_id" in d:
            raw_pid = d.get("pharmacy_id")
            if raw_pid in (None, "") or isinstance(raw_pid, bool):
                return err("Geçersiz eczane kimliği")
            try:
                pid = int(raw_pid)
            except (TypeError, ValueError):
                return err("Geçersiz eczane kimliği")
            if pid != s["pharmacy_id"]:
                if s["pharmacy_id"] is not None and conn.execute(
                    "SELECT 1 FROM count_items WHERE session_id=? AND deleted=0 LIMIT 1",
                    (sid,),
                ).fetchone():
                    return err("Okutma başladıktan sonra eczane değiştirilemez", 409)
                ph = conn.execute("SELECT id, active FROM pharmacies WHERE id=?", (pid,)).fetchone()
                if not ph or not ph["active"]:
                    return err("Seçilen aktif eczane bulunamadı", 404)
        else:
            pid = s["pharmacy_id"]

        closing_now = status == "kapali" and s["status"] != "kapali"
        closed_at = s["closed_at"]
        if closing_now:
            closed_at = now_str()
        elif status != "kapali":
            closed_at = None

        if "blind_mode" in d:
            blind_mode = 1 if d.get("blind_mode") in (True, 1, "1", "true", "evet") else 0
        else:
            blind_mode = int(s["blind_mode"] or 0)

        conn.execute(
            "UPDATE count_sessions SET name=?, note=?, status=?, stock_import_id=?, pharmacy_id=?, "
            "blind_mode=?, closed_at=? WHERE id=?",
            ((d.get("name", s["name"]) or "").strip() or s["name"],
             (d.get("note", s["note"]) or "").strip(), status, imp, pid, blind_mode, closed_at, sid))
        if "users" in d:
            try:
                _set_users(conn, sid, d["users"])
            except ValueError as e:
                conn.rollback()
                return err(str(e))
        if "zones" in d:
            _set_zones(conn, sid, d["zones"])
        db.audit(conn, g.user["id"], "oturum_guncellendi", f"#{sid} durum={status}")

    auto_backup = None
    if closing_now:
        try:
            info = db.create_backup()
            auto_backup = info["filename"]
            with db.get_conn() as conn:
                db.audit(conn, g.user["id"], "otomatik_yedek", f"oturum={sid} {auto_backup}")
        except Exception:
            auto_backup = None
    events.publish("session_updated", session_id=sid, status=status)
    return ok(auto_backup=auto_backup) if auto_backup else ok()


@bp.get("/<int:sid>/zones")
@login_required()
def list_zones(sid):
    with db.get_conn() as conn:
        s = conn.execute("SELECT status FROM count_sessions WHERE id=?", (sid,)).fetchone()
        if not s or not _can_see(conn, sid, g.user, status=s["status"]):
            return err("Oturum bulunamadı", 404)
        return ok(zones=_zones_of(conn, sid))


@bp.post("/<int:sid>/zones")
@login_required("admin", "yetkili")
def add_zones(sid):
    d = request.get_json(silent=True) or {}
    single_name = d.get("name")
    batch_names = d.get("names")
    with db.get_conn() as conn:
        s = conn.execute("SELECT status FROM count_sessions WHERE id=?", (sid,)).fetchone()
        if not s:
            return err("Oturum bulunamadı", 404)
        if s["status"] == "kapali":
            return err("Kapalı oturuma raf eklenemez", 409)
        existing = conn.execute(
            "SELECT name, sort_order FROM session_zones WHERE session_id=?", (sid,)
        ).fetchall()
        seen = {r["name"].casefold() for r in existing}
        next_order = max((r["sort_order"] for r in existing), default=-1) + 1

        if batch_names is not None:
            added = 0
            for raw in (batch_names if isinstance(batch_names, list) else []):
                nm = str(raw or "").strip()[:40]
                if not nm or nm.casefold() in seen:
                    continue
                seen.add(nm.casefold())
                conn.execute(
                    "INSERT INTO session_zones(session_id, name, sort_order) VALUES (?,?,?)",
                    (sid, nm, next_order),
                )
                next_order += 1
                added += 1
            if added == 0:
                return err("Eklenecek yeni raf adı bulunamadı")
            db.audit(conn, g.user["id"], "bolge_eklendi", f"oturum={sid} (+{added})")
        else:
            nm = str(single_name or "").strip()[:40]
            if not nm:
                return err("Raf / bölge adı zorunludur")
            if nm.casefold() in seen:
                return err("Bu raf zaten oturumda tanımlı", 409)
            conn.execute(
                "INSERT INTO session_zones(session_id, name, sort_order) VALUES (?,?,?)",
                (sid, nm, next_order),
            )
            db.audit(conn, g.user["id"], "bolge_eklendi", f"oturum={sid} {nm}")
        zones = _zones_of(conn, sid)
    return ok(zones=zones), 201


@bp.patch("/<int:sid>/zones/<int:zid>")
@login_required()
def update_zone(sid, zid):
    d = request.get_json(silent=True) or {}
    status = d.get("status")
    if status not in ZONE_STATUSES:
        return err("Geçersiz bölge durumu")
    with db.get_conn() as conn:
        s = conn.execute("SELECT status FROM count_sessions WHERE id=?", (sid,)).fetchone()
        if not s or not _can_see(conn, sid, g.user, status=s["status"]):
            return err("Oturum bulunamadı", 404)
        if s["status"] == "kapali":
            return err("Kapalı oturumda raf durumu değiştirilemez", 409)
        if g.user["role"] == "sayimci" and s["status"] != "acik":
            return err("Oturum kilitli; değişiklik yapılamaz", 409)
        zone = conn.execute(
            "SELECT * FROM session_zones WHERE id=? AND session_id=?", (zid, sid)
        ).fetchone()
        if not zone:
            return err("Raf / bölge bulunamadı", 404)
        if g.user["role"] == "sayimci":
            su = conn.execute(
                "SELECT area FROM session_users WHERE session_id=? AND user_id=?",
                (sid, g.user["id"]),
            ).fetchone()
            assigned = (su["area"] or "").strip() if su else ""
            if assigned and assigned != zone["name"]:
                return err("Yalnızca size atanan bölgenin durumunu değiştirebilirsiniz", 403)

        comp_by = g.user["id"] if status == "tamamlandi" else None
        comp_at = now_str() if status == "tamamlandi" else None
        conn.execute(
            "UPDATE session_zones SET status=?, completed_by=?, completed_at=? WHERE id=?",
            (status, comp_by, comp_at, zid),
        )
        db.audit(conn, g.user["id"], "bolge_durumu", f"oturum={sid} {zone['name']}={status}")
        zones = _zones_of(conn, sid)
    updated = next((z for z in zones if z["id"] == zid), None)
    events.publish("zone_updated", session_id=sid, zone_id=zid, status=status)
    return ok(zone=updated, zones=zones)


@bp.delete("/<int:sid>/zones/<int:zid>")
@login_required("admin", "yetkili")
def delete_zone(sid, zid):
    with db.get_conn() as conn:
        s = conn.execute("SELECT status FROM count_sessions WHERE id=?", (sid,)).fetchone()
        if not s:
            return err("Oturum bulunamadı", 404)
        if s["status"] == "kapali":
            return err("Kapalı oturumdan raf silinemez", 409)
        z = conn.execute(
            "SELECT name FROM session_zones WHERE id=? AND session_id=?", (zid, sid)
        ).fetchone()
        if not z:
            return err("Raf / bölge bulunamadı", 404)
        conn.execute("DELETE FROM session_zones WHERE id=?", (zid,))
        db.audit(conn, g.user["id"], "bolge_silindi", f"oturum={sid} {z['name']}")
        zones = _zones_of(conn, sid)
    return ok(zones=zones)


@bp.post("/<int:sid>/merge")
@login_required("admin", "yetkili")
def merge_sessions(sid):
    d = request.get_json(silent=True) or {}
    raw_sources = d.get("source_session_ids")
    if not isinstance(raw_sources, list) or not raw_sources:
        return err("Birleştirilecek en az bir kaynak oturum seçmelisiniz")

    src_ids = []
    for raw_id in raw_sources:
        if isinstance(raw_id, bool):
            return err("Geçersiz oturum kimliği")
        try:
             parsed_id = int(raw_id)
        except (TypeError, ValueError):
            return err("Geçersiz oturum kimliği")
        if parsed_id == sid:
            return err("Hedef oturum kendisiyle birleştirilemez")
        if parsed_id not in src_ids:
            src_ids.append(parsed_id)

    dry_run = bool(d.get("dry_run"))
    close_sources = d.get("close_sources", True) is not False

    with db.get_conn() as conn:
        target = conn.execute("SELECT * FROM count_sessions WHERE id=?", (sid,)).fetchone()
        if not target:
            return err("Hedef oturum bulunamadı", 404)
        if target["status"] == "kapali" and g.user["role"] != "admin":
            return err("Kapalı oturuma birleştirme yapmak için yönetici yetkisi gerekir", 403)

        ph_marks = ",".join("?" for _ in src_ids)
        src_rows = conn.execute(
            f"SELECT * FROM count_sessions WHERE id IN ({ph_marks})", src_ids
        ).fetchall()
        src_map = {r["id"]: r for r in src_rows}
        missing = [x for x in src_ids if x not in src_map]
        if missing:
            return err(f"Kaynak oturum bulunamadı: #{missing[0]}", 404)

        for s_id in src_ids:
            sr = src_map[s_id]
            if (
                target["pharmacy_id"] is not None
                and sr["pharmacy_id"] is not None
                and target["pharmacy_id"] != sr["pharmacy_id"]
            ):
                return err(
                    f"#{s_id} ({sr['name']}) farklı bir eczaneye ait olduğu için birleştirilemez",
                    409,
                )

        seen_serials = {
            (r["key"], r["serial"])
            for r in conn.execute(
                "SELECT key, serial FROM count_items "
                "WHERE session_id=? AND deleted=0 AND serial IS NOT NULL",
                (sid,),
            )
        }

        src_items = conn.execute(
            f"SELECT * FROM count_items WHERE session_id IN ({ph_marks}) AND deleted=0 "
            "ORDER BY session_id, id",
            src_ids,
        ).fetchall()

        to_insert = []
        merged_units = 0
        dup_serials = 0
        for it in src_items:
            if it["serial"] is not None:
                pair = (it["key"], it["serial"])
                if pair in seen_serials:
                    dup_serials += 1
                    continue
                seen_serials.add(pair)
            merged_units += it["qty"]
            to_insert.append((
                sid,
                it["user_id"],
                it["key"],
                it["kind"],
                it["serial"],
                it["lot"],
                it["expiry"],
                it["qty"],
                it["raw"],
                it["area"],
                None,
                it["created_at"],
            ))

        summary = {
            "dry_run": dry_run,
            "target_id": sid,
            "source_ids": src_ids,
            "merged_scans": len(to_insert),
            "merged_units": merged_units,
            "duplicate_serials_skipped": dup_serials,
        }
        if dry_run:
            return ok(**summary)

        if to_insert:
            conn.executemany(
                "INSERT INTO count_items(session_id, user_id, key, kind, serial, lot, expiry, "
                "qty, raw, area, client_uuid, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                to_insert,
            )

        existing_zones = {
            r["name"].casefold()
            for r in conn.execute("SELECT name FROM session_zones WHERE session_id=?", (sid,))
        }
        next_order = conn.execute(
            "SELECT COALESCE(MAX(sort_order), -1) + 1 FROM session_zones WHERE session_id=?",
            (sid,),
        ).fetchone()[0]
        src_zones = conn.execute(
            f"SELECT name, status FROM session_zones WHERE session_id IN ({ph_marks}) "
            "ORDER BY session_id, sort_order, id",
            src_ids,
        ).fetchall()
        for zr in src_zones:
            cf = zr["name"].casefold()
            if cf in existing_zones:
                continue
            existing_zones.add(cf)
            z_status = "sayiliyor" if zr["status"] in ("sayiliyor", "tamamlandi") else "bekliyor"
            conn.execute(
                "INSERT INTO session_zones(session_id, name, status, sort_order) VALUES (?,?,?,?)",
                (sid, zr["name"], z_status, next_order),
            )
            next_order += 1

        if close_sources:
            ts = now_str()
            conn.execute(
                f"UPDATE count_sessions SET status='kapali', closed_at=COALESCE(closed_at, ?) "
                f"WHERE id IN ({ph_marks})",
                [ts] + src_ids,
            )

        db.audit(
            conn,
            g.user["id"],
            "oturum_birlestirildi",
            f"hedef=#{sid} kaynak={src_ids} okutma={len(to_insert)} adet={merged_units} mukerrer={dup_serials}",
        )
    return ok(**summary)