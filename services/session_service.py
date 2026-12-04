"""Sayım oturumları, kullanıcı atamaları, raflar ve oturum birleştirme iş kuralları."""
import logging
import sqlite3

import db
import events
from core_time import now_str
from repositories.audit_repository import AuditRepository
from repositories.session_repository import SessionRepository
from services.errors import ConflictError, ForbiddenError, NotFoundError, ValidationError

logger = logging.getLogger("sayim")

STATUSES = ("acik", "kilitli", "kapali")
ZONE_STATUSES = ("bekliyor", "sayiliyor", "tamamlandi")


def can_see_session(conn, sid: int, user: dict, status: str | None = None, repo=None) -> bool:
    """Kullanıcının belirtilen oturumu görüp göremeyeceğini belirler."""
    if user["role"] != "sayimci":
        return True
    session_repo = repo if repo is not None else SessionRepository(conn)
    if status is None:
        row = session_repo.get_status(sid)
        if not row:
            return False
        status = row["status"]
    if status == "kapali":
        return False
    if session_repo.count_assigned_users(sid) == 0:
        return True
    return session_repo.is_user_assigned(sid, user["id"])


def zones_of(conn, sid: int) -> list[dict]:
    """Oturuma ait rafları istatistikleriyle döner (ortak yardımcı)."""
    return SessionRepository(conn).get_zones_with_stats(sid)


def _set_zones(repo: SessionRepository, sid: int, zone_names) -> None:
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

    existing = repo.get_zones_raw(sid)
    existing_cf = {r["name"].casefold(): r for r in existing}
    keep_ids = set()
    for idx, name in enumerate(cleaned):
        match = existing_cf.get(name.casefold())
        if match:
            keep_ids.add(match["id"])
            repo.update_zone_meta(match["id"], name, idx)
        else:
            keep_ids.add(repo.insert_zone(sid, name, idx))
    for r in existing:
        if r["id"] not in keep_ids:
            repo.delete_zone_by_id(r["id"])


def _set_users(repo: SessionRepository, sid: int, users) -> None:
    clean, seen = [], set()
    for u in users or []:
        uid = u.get("id") if isinstance(u, dict) else u
        area = (u.get("area") or "").strip() if isinstance(u, dict) else ""
        raw_pass = u.get("count_pass", 1) if isinstance(u, dict) else 1
        try:
            uid = int(uid)
        except (TypeError, ValueError):
            raise ValidationError("Geçersiz kullanıcı kimliği")
        try:
            c_pass = int(raw_pass or 1)
        except (TypeError, ValueError):
            c_pass = 1
        if c_pass not in (1, 2):
            raise ValidationError("Sayım turu 1 veya 2 olmalıdır")
        if uid in seen:
            continue
        row = repo.get_active_user(uid)
        if not row or not row["active"]:
            raise ValidationError(f"Kullanıcı bulunamadı veya pasif (id={uid})")
        seen.add(uid)
        clean.append((sid, uid, area, c_pass))
    repo.replace_users(sid, clean)


def _session_dict(
    repo: SessionRepository,
    r,
    *,
    users: list[dict] | None = None,
    zones: list[dict] | None = None,
) -> dict:
    sid = r["id"]
    return {
        "id": sid,
        "name": r["name"],
        "status": r["status"],
        "note": r["note"],
        "blind_mode": bool(r["blind_mode"]) if "blind_mode" in r.keys() else False,
        "stock_import_id": r["stock_import_id"],
        "stock_name": r["stock_name"],
        "pharmacy_id": r["pharmacy_id"],
        "pharmacy_name": r["pharmacy_name"],
        "pharmacy_district": r["pharmacy_district"],
        "pharmacy_pharmacist": r["pharmacy_pharmacist"],
        "pharmacy_phone": r["pharmacy_phone"],
        "pharmacy_gln": r["pharmacy_gln"] or "",
        "created_at": r["created_at"],
        "closed_at": r["closed_at"],
        "scans": r["scans"],
        "units": r["units"],
        "users": users if users is not None else repo.get_users(sid),
        "zones": zones if zones is not None else repo.get_zones_with_stats(sid),
    }


class SessionService:
    """Sayım oturumu yaşam döngüsü, raf yönetimi ve oturum birleştirme servisi."""

    def __init__(self, conn_factory=None, repo_cls=SessionRepository, audit_cls=AuditRepository):
        self._conn_factory = conn_factory
        self._repo_cls = repo_cls
        self._audit_cls = audit_cls

    def _conn(self, immediate: bool = False):
        if self._conn_factory is not None:
            return self._conn_factory()
        return db.get_conn(immediate=immediate)

    @staticmethod
    def can_see(conn, sid: int, user: dict, status: str | None = None) -> bool:
        """Tek bağlantı üzerinden oturum görünürlüğünü kontrol eder (birim testler için de uygun)."""
        return can_see_session(conn, sid, user, status=status)

    def create_session(self, data: dict, user_id: int) -> int:
        """Yeni sayım oturumu oluşturur ve olay yayınlar."""
        name = (data.get("name") or "").strip()
        if not name:
            raise ValidationError("Oturum adı gerekli")
        raw_pid = data.get("pharmacy_id")
        if raw_pid in (None, "") or isinstance(raw_pid, bool):
            raise ValidationError("Sayıma başlamak için bir eczane seçmelisiniz")
        try:
            pid = int(raw_pid)
        except (TypeError, ValueError):
            raise ValidationError("Geçersiz eczane kimliği")

        imp = data.get("stock_import_id")
        blind_mode = 1 if data.get("blind_mode") in (True, 1, "1", "true", "evet") else 0
        with self._conn() as conn:
            repo = self._repo_cls(conn)
            ph = repo.get_active_pharmacy(pid)
            if not ph or not ph["active"]:
                raise NotFoundError("Seçilen aktif eczane bulunamadı")
            if imp is not None and not repo.stock_import_exists(imp):
                raise NotFoundError("Seçilen stok kaydı bulunamadı")
            sid = repo.insert_session(
                name, imp, pid, blind_mode, (data.get("note") or "").strip(), user_id
            )
            _set_users(repo, sid, data.get("users"))
            if "zones" in data:
                _set_zones(repo, sid, data.get("zones"))
            self._audit_cls(conn).record(user_id, "oturum_acildi", f"{name} (#{sid}, {ph['name']})")
        events.publish("session_created", session_id=sid)
        return sid

    def list_sessions(self, user: dict, pharmacy_id: int | None) -> list[dict]:
        """Kullanıcının rolüne göre erişebildiği oturumları listeler."""
        with self._conn() as conn:
            repo = self._repo_cls(conn)
            if user["role"] == "sayimci":
                rows = repo.list_for_sayimci(user["id"], pharmacy_id)
            else:
                rows = repo.list_all(pharmacy_id)
            sids = [r["id"] for r in rows]
            users_map = repo.get_users_batch(sids)
            zones_map = repo.get_zones_with_stats_batch(sids)
            return [
                _session_dict(
                    repo,
                    r,
                    users=users_map.get(r["id"], []),
                    zones=zones_map.get(r["id"], []),
                )
                for r in rows
            ]

    def get_session(self, sid: int, user: dict) -> dict:
        """Tek sayım oturumunu erişim kontrolüyle getirir."""
        with self._conn() as conn:
            repo = self._repo_cls(conn)
            r = repo.get_with_details(sid)
            if not r or not can_see_session(conn, sid, user, status=r["status"]):
                raise NotFoundError("Oturum bulunamadı")
            return _session_dict(repo, r)

    def delete_session(self, sid: int, user_id: int) -> None:
        """Okutma yapılmamış oturumu siler."""
        with self._conn() as conn:
            repo = self._repo_cls(conn)
            s = repo.get_by_id(sid)
            if not s:
                raise NotFoundError("Oturum bulunamadı")
            if repo.has_active_scans(sid):
                raise ConflictError("Okutma yapılmış oturum silinemez")
            repo.delete_session(sid)
            self._audit_cls(conn).record(user_id, "oturum_silindi", f"{s['name']} (#{sid})")
        events.publish("session_deleted", session_id=sid)

    def update_session(self, sid: int, data: dict, user: dict) -> str | None:
        """Oturum bilgilerini, durumunu, stok/eczane bağını, kullanıcı ve raflarını günceller."""
        with self._conn() as conn:
            repo = self._repo_cls(conn)
            s = repo.get_by_id(sid)
            if not s:
                raise NotFoundError("Oturum bulunamadı")

            status = data.get("status", s["status"])
            if status not in STATUSES:
                raise ValidationError("Geçersiz durum")
            if s["status"] == "kapali" and status != "kapali" and user["role"] != "admin":
                raise ForbiddenError("Kapanmış oturumu yalnızca yönetici yeniden açabilir")

            imp = self._resolve_stock_import(repo, data, s["stock_import_id"])
            pid = self._resolve_pharmacy(repo, data, s["pharmacy_id"], sid)

            closing_now = status == "kapali" and s["status"] != "kapali"
            closed_at = s["closed_at"]
            if closing_now:
                closed_at = now_str()
            elif status != "kapali":
                closed_at = None

            if "blind_mode" in data:
                blind_mode = 1 if data.get("blind_mode") in (True, 1, "1", "true", "evet") else 0
            else:
                blind_mode = int(s["blind_mode"] or 0)

            repo.update_session(
                sid,
                (data.get("name", s["name"]) or "").strip() or s["name"],
                (data.get("note", s["note"]) or "").strip(),
                status,
                imp,
                pid,
                blind_mode,
                closed_at,
            )
            if "users" in data:
                _set_users(repo, sid, data["users"])
            if "zones" in data:
                _set_zones(repo, sid, data["zones"])
            self._audit_cls(conn).record(user["id"], "oturum_guncellendi", f"#{sid} durum={status}")

        auto_backup = None
        if closing_now:
            try:
                info = db.create_backup()
                auto_backup = info["filename"]
                with self._conn() as conn:
                    self._audit_cls(conn).record(
                        user["id"], "otomatik_yedek", f"oturum={sid} {auto_backup}"
                    )
            except Exception:
                logger.exception("Oturum kapanışı otomatik yedekleme başarısız (oturum=%s)", sid)
                auto_backup = None
        events.publish("session_updated", session_id=sid, status=status)
        return auto_backup

    @staticmethod
    def _resolve_stock_import(repo: SessionRepository, data: dict, current_imp):
        if "stock_import_id" not in data:
            return current_imp
        raw_imp = data.get("stock_import_id")
        if raw_imp in (None, ""):
            imp = None
        elif isinstance(raw_imp, bool):
            raise ValidationError("Geçersiz stok kaydı kimliği")
        else:
            try:
                imp = int(raw_imp)
            except (TypeError, ValueError):
                raise ValidationError("Geçersiz stok kaydı kimliği")
        if imp != current_imp and imp is not None and not repo.stock_import_exists(imp):
            raise NotFoundError("Seçilen stok kaydı bulunamadı")
        return imp

    @staticmethod
    def _resolve_pharmacy(repo: SessionRepository, data: dict, current_pid, sid: int):
        if "pharmacy_id" not in data:
            return current_pid
        raw_pid = data.get("pharmacy_id")
        if raw_pid in (None, "") or isinstance(raw_pid, bool):
            raise ValidationError("Geçersiz eczane kimliği")
        try:
            pid = int(raw_pid)
        except (TypeError, ValueError):
            raise ValidationError("Geçersiz eczane kimliği")
        if pid != current_pid:
            if current_pid is not None and repo.has_active_scans(sid):
                raise ConflictError("Okutma başladıktan sonra eczane değiştirilemez")
            ph = repo.get_active_pharmacy(pid)
            if not ph or not ph["active"]:
                raise NotFoundError("Seçilen aktif eczane bulunamadı")
        return pid

    def list_zones(self, sid: int, user: dict) -> list[dict]:
        """Oturumun raflarını erişim kontrolüyle listeler."""
        with self._conn() as conn:
            repo = self._repo_cls(conn)
            s = repo.get_status(sid)
            if not s or not can_see_session(conn, sid, user, status=s["status"]):
                raise NotFoundError("Oturum bulunamadı")
            return repo.get_zones_with_stats(sid)

    def add_zones(self, sid: int, data: dict, user_id: int) -> list[dict]:
        """Oturuma tekli veya toplu raf ekler."""
        single_name = data.get("name")
        batch_names = data.get("names")
        with self._conn() as conn:
            repo = self._repo_cls(conn)
            audit = self._audit_cls(conn)
            s = repo.get_status(sid)
            if not s:
                raise NotFoundError("Oturum bulunamadı")
            if s["status"] == "kapali":
                raise ConflictError("Kapalı oturuma raf eklenemez")
            existing = repo.get_zones_raw(sid)
            seen = {r["name"].casefold() for r in existing}
            next_order = max((r["sort_order"] for r in existing), default=-1) + 1

            if batch_names is not None:
                added = 0
                for raw in (batch_names if isinstance(batch_names, list) else []):
                    nm = str(raw or "").strip()[:40]
                    if not nm or nm.casefold() in seen:
                        continue
                    seen.add(nm.casefold())
                    repo.insert_zone(sid, nm, next_order)
                    next_order += 1
                    added += 1
                if added == 0:
                    raise ValidationError("Eklenecek yeni raf adı bulunamadı")
                audit.record(user_id, "bolge_eklendi", f"oturum={sid} (+{added})")
            else:
                nm = str(single_name or "").strip()[:40]
                if not nm:
                    raise ValidationError("Raf / bölge adı zorunludur")
                if nm.casefold() in seen:
                    raise ConflictError("Bu raf zaten oturumda tanımlı")
                repo.insert_zone(sid, nm, next_order)
                audit.record(user_id, "bolge_eklendi", f"oturum={sid} {nm}")
            return repo.get_zones_with_stats(sid)

    def update_zone(self, sid: int, zid: int, status: str | None, user: dict) -> tuple[dict | None, list[dict]]:
        """Raf durumunu günceller ve olay yayınlar."""
        if status not in ZONE_STATUSES:
            raise ValidationError("Geçersiz bölge durumu")
        with self._conn() as conn:
            repo = self._repo_cls(conn)
            s = repo.get_status(sid)
            if not s or not can_see_session(conn, sid, user, status=s["status"]):
                raise NotFoundError("Oturum bulunamadı")
            if s["status"] == "kapali":
                raise ConflictError("Kapalı oturumda raf durumu değiştirilemez")
            if user["role"] == "sayimci" and s["status"] != "acik":
                raise ConflictError("Oturum kilitli; değişiklik yapılamaz")
            zone = repo.get_zone(sid, zid)
            if not zone:
                raise NotFoundError("Raf / bölge bulunamadı")
            if user["role"] == "sayimci":
                assigned = repo.get_user_area(sid, user["id"])
                if assigned and assigned != zone["name"]:
                    raise ForbiddenError("Yalnızca size atanan bölgenin durumunu değiştirebilirsiniz")

            comp_by = user["id"] if status == "tamamlandi" else None
            comp_at = now_str() if status == "tamamlandi" else None
            repo.update_zone_status(zid, status, comp_by, comp_at)
            self._audit_cls(conn).record(user["id"], "bolge_durumu", f"oturum={sid} {zone['name']}={status}")
            zones = repo.get_zones_with_stats(sid)
        updated = next((z for z in zones if z["id"] == zid), None)
        events.publish("zone_updated", session_id=sid, zone_id=zid, status=status)
        return updated, zones

    def delete_zone(self, sid: int, zid: int, user_id: int) -> list[dict]:
        """Oturumdan raf siler."""
        with self._conn() as conn:
            repo = self._repo_cls(conn)
            s = repo.get_status(sid)
            if not s:
                raise NotFoundError("Oturum bulunamadı")
            if s["status"] == "kapali":
                raise ConflictError("Kapalı oturumdan raf silinemez")
            z = repo.get_zone(sid, zid)
            if not z:
                raise NotFoundError("Raf / bölge bulunamadı")
            repo.delete_zone_by_id(zid)
            self._audit_cls(conn).record(user_id, "bolge_silindi", f"oturum={sid} {z['name']}")
            return repo.get_zones_with_stats(sid)

    @staticmethod
    def _parse_source_session_ids(raw_sources, target_sid: int) -> list[int]:
        if not isinstance(raw_sources, list) or not raw_sources:
            raise ValidationError("Birleştirilecek en az bir kaynak oturum seçmelisiniz")
        src_ids: list[int] = []
        for raw_id in raw_sources:
            if isinstance(raw_id, bool):
                raise ValidationError("Geçersiz oturum kimliği")
            try:
                parsed_id = int(raw_id)
            except (TypeError, ValueError):
                raise ValidationError("Geçersiz oturum kimliği")
            if parsed_id == target_sid:
                raise ValidationError("Hedef oturum kendisiyle birleştirilemez")
            if parsed_id not in src_ids:
                src_ids.append(parsed_id)
        return src_ids

    @staticmethod
    def _validate_merge_targets(repo, sid: int, src_ids: list[int], user: dict) -> None:
        target = repo.get_by_id(sid)
        if not target:
            raise NotFoundError("Hedef oturum bulunamadı")
        if target["status"] == "kapali" and user["role"] != "admin":
            raise ForbiddenError("Kapalı oturuma birleştirme yapmak için yönetici yetkisi gerekir")
        if "blind_mode" in target.keys() and target["blind_mode"]:
            raise ValidationError("Çift kör (blind) hedef oturuma birleştirme yapılamaz")

        src_rows = repo.get_by_ids(src_ids)
        src_map = {r["id"]: r for r in src_rows}
        missing = [x for x in src_ids if x not in src_map]
        if missing:
            raise NotFoundError(f"Kaynak oturum bulunamadı: #{missing[0]}")

        for s_id in src_ids:
            sr = src_map[s_id]
            if "blind_mode" in sr.keys() and sr["blind_mode"]:
                raise ValidationError(f"#{s_id} ({sr['name']}) çift kör (blind) oturum olduğu için birleştirilemez")
            if (
                target["pharmacy_id"] is not None
                and sr["pharmacy_id"] is not None
                and target["pharmacy_id"] != sr["pharmacy_id"]
            ):
                raise ConflictError(
                    f"#{s_id} ({sr['name']}) farklı bir eczaneye ait olduğu için birleştirilemez"
                )

    @staticmethod
    def _collect_merge_rows(sid: int, src_items, seen_serials: set) -> tuple[list[tuple], int, int]:
        to_insert: list[tuple] = []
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
                sid, it["user_id"], it["key"], it["kind"], it["serial"],
                it["lot"], it["expiry"], it["qty"], it["raw"], it["area"],
                None, it["created_at"],
            ))
        return to_insert, merged_units, dup_serials

    def _merge_zones(self, repo, sid: int, src_ids: list[int]) -> None:
        existing_zones = {r["name"].casefold() for r in repo.get_zones_raw(sid)}
        next_order = repo.get_max_zone_sort_order(sid)
        for zr in repo.get_source_zones(src_ids):
            cf = zr["name"].casefold()
            if cf in existing_zones:
                continue
            existing_zones.add(cf)
            z_status = "sayiliyor" if zr["status"] in ("sayiliyor", "tamamlandi") else "bekliyor"
            repo.insert_zone(sid, zr["name"], next_order, status=z_status)
            next_order += 1

    def merge_sessions(self, sid: int, data: dict, user: dict) -> dict:
        """Kaynak oturumlardaki okutma ve rafları hedef oturumda birleştirir."""
        src_ids = self._parse_source_session_ids(data.get("source_session_ids"), sid)
        dry_run = bool(data.get("dry_run"))
        close_sources = data.get("close_sources", True) is not False

        with self._conn() as ro_conn:
            ro_repo = self._repo_cls(ro_conn)
            self._validate_merge_targets(ro_repo, sid, src_ids, user)
            seen_serials = ro_repo.get_active_serials(sid)
            src_items = ro_repo.get_items_for_sessions(src_ids)

        to_insert, merged_units, dup_serials = self._collect_merge_rows(sid, src_items, seen_serials)
        summary = {
            "dry_run": dry_run,
            "target_id": sid,
            "source_ids": src_ids,
            "merged_scans": len(to_insert),
            "merged_units": merged_units,
            "duplicate_serials_skipped": dup_serials,
        }
        if dry_run:
            return summary

        with self._conn(immediate=True) as conn:
            repo = self._repo_cls(conn)
            self._validate_merge_targets(repo, sid, src_ids, user)
            live_serials = repo.get_active_serials(sid)
            filtered_rows = [
                row for row in to_insert
                if row[4] is None or (row[2], row[4]) not in live_serials
            ]
            if len(filtered_rows) != len(to_insert):
                dup_serials += len(to_insert) - len(filtered_rows)
                merged_units = sum(row[7] for row in filtered_rows)
                to_insert = filtered_rows
                summary["merged_scans"] = len(to_insert)
                summary["merged_units"] = merged_units
                summary["duplicate_serials_skipped"] = dup_serials

            if to_insert:
                try:
                    repo.bulk_insert_merged_items(to_insert)
                except sqlite3.IntegrityError:
                    raise ConflictError("Eşzamanlı okutma nedeniyle mükerrer seri çakışması oluştu; tekrar deneyin")
            self._merge_zones(repo, sid, src_ids)
            if close_sources:
                repo.close_sessions(src_ids, now_str())
            self._audit_cls(conn).record(
                user["id"],
                "oturum_birlestirildi",
                f"hedef=#{sid} kaynak={src_ids} okutma={len(to_insert)} adet={merged_units} mukerrer={dup_serials}",
            )
        events.publish("session_merged", session_id=sid, merged_scans=summary["merged_scans"])
        return summary
