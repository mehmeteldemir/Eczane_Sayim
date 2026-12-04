"""Çift kör sayım tur karşılaştırma ve hakem onayı mutabakat yardımcıları."""
from core_time import now_str
from services.errors import ForbiddenError, ValidationError


def resolve_blind_qty(p1: float, p2: float, res_row) -> tuple[float, str]:
    """İki tur adetleri ile hakem onayından nihai sayım adedini ve mutabakat durumunu döner."""
    if res_row is not None:
        return round(float(res_row["resolved_qty"]), 3), "onaylandi"
    if p1 == p2:
        return p1, "eslesti"
    return p1, "uyusmazlik"


def get_blind_comparison(
    service,
    sid: int,
    only_conflict: bool,
    *,
    require_session_fn,
    build_rows_fn,
    num_fn,
) -> dict:
    """Çift kör modda 1. ve 2. tur karşılaştırmasını döner."""
    with service._conn() as conn:
        repo = service._repo_cls(conn)
        sess = require_session_fn(repo, sid)
        rows = build_rows_fn(repo, sess)
        res_meta = {
            key: {
                "note": r["note"] or "",
                "resolved_at": r["resolved_at"] or "",
                "resolved_by": r["resolved_by_name"] or "",
            }
            for key, r in repo.get_blind_resolutions_map(sid).items()
        }
        pass_users = repo.get_blind_pass_users(sid)

    items = []
    matched = conflicts = resolved = 0
    for r in rows:
        p1 = r.get("pass1_qty", num_fn(r["counted"]))
        p2 = r.get("pass2_qty", 0)
        b_st = r.get("blind_status") or ("eslesti" if p1 == p2 else "uyusmazlik")
        if b_st == "onaylandi":
            resolved += 1
        elif b_st == "uyusmazlik":
            conflicts += 1
        else:
            matched += 1

        if only_conflict and b_st != "uyusmazlik":
            continue
        rm = res_meta.get(r["key"], {})
        pu = pass_users.get(r["key"], {})
        items.append({
            "key": r["key"],
            "name": r["name"],
            "kind": r["kind"],
            "reg_type": r["reg_type"],
            "cold_chain": r["cold_chain"],
            "stock": num_fn(r["stock"]) if r["stock"] is not None else None,
            "pass1_qty": p1,
            "pass2_qty": p2,
            "pass_diff": num_fn(p1 - p2),
            "pass1_users": pu.get(1, ""),
            "pass2_users": pu.get(2, ""),
            "resolved_qty": r.get("resolved_qty"),
            "final_counted": num_fn(r["counted"]),
            "blind_status": b_st,
            "note": rm.get("note", ""),
            "resolved_by": rm.get("resolved_by", ""),
            "resolved_at": rm.get("resolved_at", ""),
        })

    items.sort(key=lambda x: (
        0 if x["blind_status"] == "uyusmazlik" else (1 if x["blind_status"] == "onaylandi" else 2),
        -abs(x["pass_diff"]),
        x["key"],
    ))
    return {
        "session": {
            "id": sess["id"],
            "name": sess["name"],
            "status": sess["status"],
            "blind_mode": bool(sess["blind_mode"]),
        },
        "summary": {"total": len(rows), "matched": matched, "conflicts": conflicts, "resolved": resolved},
        "items": items,
    }


def resolve_blind_conflict(service, sid: int, data: dict, user: dict, *, require_session_fn) -> dict:
    """Çift kör tur uyuşmazlığı için hakem onayı kaydeder veya kaldırır."""
    key = str(data.get("key") or "").strip()
    if not key:
        raise ValidationError("Ürün barkodu gerekli")

    clear_flag = bool(data.get("clear"))
    raw_qty = data.get("resolved_qty")
    note = str(data.get("note") or "").strip()[:200]

    with service._conn() as conn:
        repo = service._repo_cls(conn)
        sess = require_session_fn(repo, sid)
        if sess["status"] == "kapali" and user["role"] != "admin":
            raise ForbiddenError("Kapalı oturumda hakem onayı yalnızca yönetici tarafından değiştirilebilir")

        if clear_flag:
            repo.delete_blind_resolution(sid, key)
            service._audit_cls(conn).record(user["id"], "cift_kor_onay_kaldirildi", f"oturum={sid} {key}")
            return {"cleared": True, "key": key}

        if isinstance(raw_qty, bool) or raw_qty in (None, ""):
            raise ValidationError("Onaylanan nihai adet girilmelidir")
        try:
            qty = int(raw_qty)
        except (TypeError, ValueError):
            raise ValidationError("Onaylanan adet tam sayı olmalıdır")
        if qty < 0 or qty > 100_000:
            raise ValidationError("Onaylanan adet 0-100000 arasında olmalıdır")

        ts = now_str()
        repo.upsert_blind_resolution(sid, key, qty, note or None, user["id"], ts)
        service._audit_cls(conn).record(user["id"], "cift_kor_hakem_onayi", f"oturum={sid} {key} nihai={qty}")
    return {"key": key, "resolved_qty": qty, "resolved_at": ts}
