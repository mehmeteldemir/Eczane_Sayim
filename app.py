import os
import queue
import re
import secrets
import socket
import threading
import time
from datetime import date, datetime, timedelta

from flask import Flask, Response, g, render_template, request, send_file, stream_with_context
from werkzeug.security import check_password_hash, generate_password_hash

import logging

import config
import db
import events
import maintenance
import security
from common import FMT, err, fmt_date_tr, login_required, now, now_str, ok

logger = logging.getLogger("sayim")

app = Flask(__name__)
app.json.ensure_ascii = False          # Flask >= 2.2: Türkçe karakterler bozulmasın
app.secret_key = security.resolve_secret_key(config.SECRET_KEY, config.BASE_DIR)
app.config["SEND_FILE_MAX_AGE_DEFAULT"] = 0
app.config["TEMPLATES_AUTO_RELOAD"] = True
_STARTED_MONOTONIC = time.monotonic()

ROLES = ("admin", "yetkili", "sayimci")
USERNAME_RE = re.compile(r"^[a-z0-9._-]{3,32}$")
BACKUP_NAME_RE = re.compile(r"^sayim_\d{8}_\d{6}(?:_\d{1,3})?\.db$")
SSE_TOKEN_RECHECK_SEC = 30.0

_CSP_POLICY = (
    "default-src 'self'; "
    "script-src 'self'; "
    "style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data: blob:; "
    "font-src 'self'; "
    "connect-src 'self'; "
    "object-src 'none'; "
    "base-uri 'self'; "
    "frame-ancestors 'none'; "
    "form-action 'self'"
)

_login_ip_lock = threading.Lock()
_login_ip_failures: dict[str, list[float]] = {}
_MAX_TRACKED_LOGIN_IPS = 2048


def reset_login_rate_limiter() -> None:
    with _login_ip_lock:
        _login_ip_failures.clear()


def _check_login_ip_limit(ip: str) -> int | None:
    """IP sınırını aştıysa kalan bekleme süresini (sn), aşmadıysa None döner."""
    max_attempts = max(int(config.LOGIN_RATE_LIMIT_MAX or 0), 0)
    window_sec = max(int(config.LOGIN_RATE_LIMIT_WINDOW_SEC or 0), 1)
    if max_attempts <= 0:
        return None
    now_mono = time.monotonic()
    cutoff = now_mono - window_sec
    with _login_ip_lock:
        hits = [t for t in _login_ip_failures.get(ip, ()) if t > cutoff]
        if hits:
            _login_ip_failures[ip] = hits
        else:
            _login_ip_failures.pop(ip, None)
        if len(hits) >= max_attempts:
            retry_after = max(1, int(hits[0] + window_sec - now_mono) + 1)
            return retry_after
    return None


def _record_login_ip_failure(ip: str) -> None:
    max_attempts = max(int(config.LOGIN_RATE_LIMIT_MAX or 0), 0)
    window_sec = max(int(config.LOGIN_RATE_LIMIT_WINDOW_SEC or 0), 1)
    if max_attempts <= 0:
        return
    now_mono = time.monotonic()
    cutoff = now_mono - window_sec
    with _login_ip_lock:
        if len(_login_ip_failures) >= _MAX_TRACKED_LOGIN_IPS and ip not in _login_ip_failures:
            stale = [k for k, v in _login_ip_failures.items() if not v or v[-1] <= cutoff]
            for k in stale:
                _login_ip_failures.pop(k, None)
            if len(_login_ip_failures) >= _MAX_TRACKED_LOGIN_IPS:
                oldest_ip = min(_login_ip_failures, key=lambda k: _login_ip_failures[k][-1])
                _login_ip_failures.pop(oldest_ip, None)
        hits = [t for t in _login_ip_failures.get(ip, ()) if t > cutoff]
        hits.append(now_mono)
        _login_ip_failures[ip] = hits


@app.before_request
def _block_during_maintenance():
    if maintenance.is_active() and request.path.startswith("/api/"):
        resp, status = err("Sistem bakımda (yedek geri yükleniyor). Lütfen birazdan tekrar deneyin.", 503)
        resp.headers["Retry-After"] = "10"
        return resp, status
    return None


@app.after_request
def _apply_security_headers(response):
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
    response.headers.setdefault("Content-Security-Policy", _CSP_POLICY)
    return response


def get_lan_ips() -> list[str]:
    ips = []
    for target in (("8.8.8.8", 80), ("10.255.255.255", 1)):
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                s.connect(target)
                ip = s.getsockname()[0]
                if ip and not ip.startswith(("127.", "169.254.")) and ip not in ips:
                    ips.append(ip)
            finally:
                s.close()
        except OSError:
            pass
    try:
        for ip in socket.gethostbyname_ex(socket.gethostname())[2]:
            if ip and not ip.startswith(("127.", "169.254.")) and ip not in ips:
                ips.append(ip)
    except OSError:
        pass
    return ips


# ---------------------------------------------------------------- yardımcılar
def temp_password():
    return secrets.token_urlsafe(7)


def public_user(r):
    return {"id": r["id"], "username": r["username"], "full_name": r["full_name"],
            "role": r["role"], "active": bool(r["active"]),
            "must_change_password": bool(r["must_change_password"]),
            "locked_until": r["locked_until"], "created_at": r["created_at"]}


def password_error(pw):
    if len(pw or "") < config.MIN_PASSWORD_LEN:
        return f"Şifre en az {config.MIN_PASSWORD_LEN} karakter olmalı"
    return None


# ---------------------------------------------------------------- oturum
@app.get("/api/health")
def health():
    try:
        with db.get_conn() as conn:
            conn.execute("SELECT 1").fetchone()
    except Exception:
        return err("Veritabanı erişilemiyor", 503)
    ts = now_str()
    return ok(
        status="ok",
        db="ok",
        uptime_sec=int(time.monotonic() - _STARTED_MONOTONIC),
        server_time=ts,
        time=ts,
    )


@app.post("/api/login")
def login():
    client_ip = (request.remote_addr or "unknown").strip()
    retry_after = _check_login_ip_limit(client_ip)
    if retry_after is not None:
        resp, status = err(
            "Çok fazla başarısız giriş denemesi yapıldı. Lütfen biraz bekleyip tekrar deneyin.",
            429,
        )
        resp.headers["Retry-After"] = str(retry_after)
        return resp, status

    data = request.get_json(silent=True) or {}
    username = (data.get("username") or "").strip().lower()
    password = data.get("password") or ""
    bad = "Kullanıcı adı veya şifre hatalı"

    with db.get_conn() as conn:
        u = conn.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()
        if not u or not u["active"]:
            _record_login_ip_failure(client_ip)
            return err(bad, 401)

        if u["locked_until"] and u["locked_until"] > now_str():
            _record_login_ip_failure(client_ip)
            return err(f"Hesap geçici olarak kilitli ({fmt_date_tr(u['locked_until'])} saatine kadar)", 423)

        if not check_password_hash(u["password_hash"], password):
            _record_login_ip_failure(client_ip)
            fails = u["failed_logins"] + 1
            locked = None
            if fails >= config.MAX_FAILED_LOGINS:
                locked = (now() + timedelta(minutes=config.LOCK_MINUTES)).strftime(FMT)
                fails = 0
                db.audit(conn, u["id"], "hesap_kilitlendi", f"{config.LOCK_MINUTES} dk")
            conn.execute("UPDATE users SET failed_logins=?, locked_until=? WHERE id=?",
                         (fails, locked, u["id"]))
            return err(bad, 401)

        conn.execute("UPDATE users SET failed_logins=0, locked_until=NULL WHERE id=?", (u["id"],))
        conn.execute("DELETE FROM tokens WHERE expires_at < ?", (now_str(),))
        token = secrets.token_urlsafe(32)
        exp = (now() + timedelta(hours=config.TOKEN_TTL_HOURS)).strftime(FMT)
        conn.execute("INSERT INTO tokens(token, user_id, expires_at) VALUES (?,?,?)",
                     (security.hash_token(token), u["id"], exp))
        db.audit(conn, u["id"], "giris", request.remote_addr or "")
        user_data = public_user(u)
        user_data["locked_until"] = None
        return ok(token=token, expires_at=exp, user=user_data)


@app.post("/api/logout")
@login_required(allow_pending=True)
def logout():
    with db.get_conn() as conn:
        conn.execute("DELETE FROM tokens WHERE token = ?", (security.hash_token(g.token),))
        db.audit(conn, g.user["id"], "cikis")
    return ok()


@app.get("/api/me")
@login_required(allow_pending=True)
def me():
    return ok(user=public_user(g.user))


@app.post("/api/me/password")
@login_required(allow_pending=True)
def change_password():
    data = request.get_json(silent=True) or {}
    old, new = data.get("old_password") or "", data.get("new_password") or ""
    if not check_password_hash(g.user["password_hash"], old):
        return err("Mevcut şifre hatalı", 400)
    if old == new:
        return err("Yeni şifre eskisiyle aynı olamaz", 400)
    if (msg := password_error(new)):
        return err(msg)
    with db.get_conn() as conn:
        conn.execute("UPDATE users SET password_hash=?, must_change_password=0 WHERE id=?",
                     (generate_password_hash(new), g.user["id"]))
        conn.execute("DELETE FROM tokens WHERE user_id=? AND token<>?",
                     (g.user["id"], security.hash_token(g.token)))
        db.audit(conn, g.user["id"], "sifre_degisti")
    return ok()


# ---------------------------------------------------------------- kullanıcı yönetimi
@app.get("/api/users")
@login_required("admin", "yetkili")
def list_users():
    with db.get_conn() as conn:
        if g.user["role"] == "yetkili":
            rows = conn.execute(
                "SELECT id, username, full_name, role, active FROM users "
                "WHERE active = 1 ORDER BY username").fetchall()
            users = [{"id": r["id"], "username": r["username"],
                      "full_name": r["full_name"], "role": r["role"],
                      "active": bool(r["active"])} for r in rows]
        else:
            rows = conn.execute("SELECT * FROM users ORDER BY username").fetchall()
            users = [public_user(r) for r in rows]
    return ok(users=users)


@app.post("/api/users")
@login_required("admin")
def create_user():
    data = request.get_json(silent=True) or {}
    username = (data.get("username") or "").strip().lower()
    role = data.get("role") or "sayimci"
    if not USERNAME_RE.match(username):
        return err("Kullanıcı adı 3-32 karakter; küçük harf, rakam, . _ - kullanılabilir")
    if role not in ROLES:
        return err("Geçersiz rol")
    pwd = data.get("password") or temp_password()
    if (msg := password_error(pwd)):
        return err(msg)
    with db.get_conn() as conn:
        if conn.execute("SELECT 1 FROM users WHERE username=?", (username,)).fetchone():
            return err("Bu kullanıcı adı zaten var", 409)
        cur = conn.execute(
            "INSERT INTO users(username, full_name, password_hash, role, must_change_password) "
            "VALUES (?,?,?,?,1)",
            (username, (data.get("full_name") or "").strip(), generate_password_hash(pwd), role))
        db.audit(conn, g.user["id"], "kullanici_eklendi", f"{username} ({role})")
        new_id = cur.lastrowid
    return ok(id=new_id, username=username, temp_password=pwd), 201


@app.patch("/api/users/<int:uid>")
@login_required("admin")
def update_user(uid):
    data = request.get_json(silent=True) or {}
    with db.get_conn() as conn:
        u = conn.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
        if not u:
            return err("Kullanıcı bulunamadı", 404)

        new_role = data.get("role", u["role"])
        new_active = int(bool(data.get("active", u["active"])))
        if new_role not in ROLES:
            return err("Geçersiz rol")

        losing_admin = u["role"] == "admin" and u["active"] and \
            (new_role != "admin" or not new_active)
        if losing_admin:
            if uid == g.user["id"]:
                return err("Kendi yönetici yetkinizi veya hesabınızı kapatamazsınız")
            n_admin = conn.execute(
                "SELECT COUNT(*) FROM users WHERE role='admin' AND active=1").fetchone()[0]
            if n_admin <= 1:
                return err("Son aktif yönetici değiştirilemez")

        full_name = (data.get("full_name", u["full_name"]) or "").strip()
        conn.execute("UPDATE users SET full_name=?, role=?, active=? WHERE id=?",
                     (full_name, new_role, new_active, uid))

        result = {}
        kill_sessions = not new_active
        if data.get("reset_password"):
            pwd = temp_password()
            conn.execute("UPDATE users SET password_hash=?, must_change_password=1, "
                         "failed_logins=0, locked_until=NULL WHERE id=?",
                         (generate_password_hash(pwd), uid))
            result["temp_password"] = pwd
            kill_sessions = True
            db.audit(conn, g.user["id"], "sifre_sifirlandi", u["username"])
        if data.get("unlock"):
            conn.execute("UPDATE users SET failed_logins=0, locked_until=NULL WHERE id=?", (uid,))
        if kill_sessions:
            conn.execute("DELETE FROM tokens WHERE user_id=?", (uid,))
        db.audit(conn, g.user["id"], "kullanici_guncellendi",
                 f"{u['username']} rol={new_role} aktif={new_active}")
    return ok(**result)


@app.delete("/api/users/<int:uid>")
@login_required("admin")
def delete_user(uid):
    with db.get_conn() as conn:
        u = conn.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
        if not u:
            return err("Kullanıcı bulunamadı", 404)
        if uid == g.user["id"]:
            return err("Kendi hesabınızı silemezsiniz", 400)
        if u["role"] == "admin" and u["active"]:
            n_admin = conn.execute(
                "SELECT COUNT(*) FROM users WHERE role='admin' AND active=1"
            ).fetchone()[0]
            if n_admin <= 1:
                return err("Son aktif yönetici silinemez", 400)

        has_refs = any(
            conn.execute(q_sql, params).fetchone() is not None
            for q_sql, params in (
                ("SELECT 1 FROM count_items WHERE user_id=? LIMIT 1", (uid,)),
                ("SELECT 1 FROM count_sessions WHERE created_by=? LIMIT 1", (uid,)),
                ("SELECT 1 FROM session_users WHERE user_id=? LIMIT 1", (uid,)),
                ("SELECT 1 FROM stock_imports WHERE created_by=? LIMIT 1", (uid,)),
                ("SELECT 1 FROM pharmacies WHERE created_by=? LIMIT 1", (uid,)),
                ("SELECT 1 FROM session_zones WHERE completed_by=? LIMIT 1", (uid,)),
                ("SELECT 1 FROM recount_tasks WHERE checked_by=? OR created_by=? LIMIT 1", (uid, uid)),
                ("SELECT 1 FROM blind_resolutions WHERE resolved_by=? LIMIT 1", (uid,)),
                ("SELECT 1 FROM session_signatures WHERE signed_by=? LIMIT 1", (uid,)),
            )
        )
        if has_refs:
            return err(
                "Bu kullanıcıya bağlı geçmiş sayım, oturum, stok veya eczane kaydı bulunduğu için silinemez; hesabını pasife alabilirsiniz",
                409,
            )

        conn.execute("DELETE FROM tokens WHERE user_id=?", (uid,))
        conn.execute("DELETE FROM users WHERE id=?", (uid,))
        db.audit(conn, g.user["id"], "kullanici_silindi", u["username"])
    return ok(deleted=u["username"])


@app.get("/api/audit")
@login_required("admin")
def audit_log():
    limit = min(max(request.args.get("limit", 100, type=int), 1), 500)
    q = (request.args.get("q") or "").strip()
    action = (request.args.get("action") or "").strip()
    where, params = [], []
    if action:
        where.append("a.action = ?")
        params.append(action)
    if q:
        like = f"%{q}%"
        where.append("(a.action LIKE ? OR COALESCE(a.detail, '') LIKE ? OR COALESCE(u.username, '') LIKE ?)")
        params.extend([like, like, like])
    w_sql = ("WHERE " + " AND ".join(where)) if where else ""
    params.append(limit)
    with db.get_conn() as conn:
        rows = conn.execute(
            "SELECT a.id, a.created_at, a.action, a.detail, u.username "
            f"FROM audit_log a LEFT JOIN users u ON u.id = a.user_id {w_sql} "
            "ORDER BY a.id DESC LIMIT ?", params).fetchall()
    return ok(items=[dict(r) for r in rows])


@app.get("/api/config")
@login_required()
def app_config():
    return ok(config={
        "show_stock_to_counter": config.SHOW_STOCK_TO_COUNTER,
        "max_qty_per_scan": config.MAX_QTY_PER_SCAN,
        "undo_window_minutes": config.UNDO_WINDOW_MINUTES,
        "expiry_warn_days": config.EXPIRY_WARN_DAYS,
        "expired_policy": config.EXPIRED_POLICY,
        "require_datamatrix_for_drugs": config.REQUIRE_DATAMATRIX_FOR_DRUGS,
        "diff_tolerance_qty": config.DIFF_TOLERANCE_QTY,
        "diff_tolerance_pct": config.DIFF_TOLERANCE_PCT,
        "anomaly_high_qty": config.ANOMALY_HIGH_QTY,
        "auto_backup_hours": config.AUTO_BACKUP_HOURS,
        "max_upload_mb": config.MAX_UPLOAD_MB,
    })


@app.get("/api/backups")
@login_required("admin")
def list_backups():
    return ok(backups=db.list_backups())


@app.post("/api/backups")
@login_required("admin")
def create_backup():
    info = db.create_backup()
    with db.get_conn() as conn:
        db.audit(conn, g.user["id"], "yedek_alindi", info["filename"])
    return ok(backup=info), 201


@app.get("/api/backups/<filename>")
@login_required("admin")
def download_backup(filename):
    if not BACKUP_NAME_RE.match(filename):
        return err("Geçersiz yedek dosya adı", 400)
    path = os.path.abspath(os.path.join(config.BACKUP_DIR, filename))
    if not os.path.isfile(path):
        return err("Yedek bulunamadı", 404)
    return send_file(path, as_attachment=True, download_name=filename)


@app.post("/api/backups/<filename>/restore")
@login_required("admin")
def restore_backup_route(filename):
    try:
        with maintenance.maintenance_window():
            info = db.restore_backup(filename)
    except RuntimeError as e:
        return err(str(e), 409)
    except ValueError as e:
        return err(str(e), 400)
    except FileNotFoundError as e:
        return err(str(e), 404)
    logger.warning("Yedek geri yüklendi: %s (kullanıcı=%s)", filename, g.user["username"])
    with db.get_conn() as conn:
        db.audit(conn, g.user["id"], "yedek_geri_yuklendi",
                 f"{filename} (önceki: {info['safety_backup']})")
    return ok(**info)


@app.delete("/api/backups/<filename>")
@login_required("admin")
def delete_backup_route(filename):
    try:
        info = db.delete_backup(filename)
    except ValueError as e:
        return err(str(e), 400)
    except FileNotFoundError as e:
        return err(str(e), 404)
    with db.get_conn() as conn:
        db.audit(conn, g.user["id"], "yedek_silindi", filename)
    return ok(**info)


@app.get("/api/system/integrity")
@login_required("admin")
def system_integrity_route():
    try:
        report = db.check_integrity(None)
    except Exception:
        logger.exception("Veritabanı bütünlük kontrolü başarısız")
        return err("Bütünlük kontrolü çalıştırılamadı; ayrıntılar sunucu logunda", 500)
    return ok(integrity=report)


@app.get("/api/backups/<filename>/verify")
@login_required("admin")
def verify_backup_route(filename):
    try:
        report = db.check_integrity(filename)
    except ValueError as e:
        return err(str(e), 400)
    except FileNotFoundError as e:
        return err(str(e), 404)
    return ok(integrity=report)


def run_scheduled_backup_if_due(now_dt: datetime | None = None) -> dict | None:
    hours = int(config.AUTO_BACKUP_HOURS or 0)
    if hours <= 0:
        return None
    ref_now = now_dt or datetime.now()
    existing = db.list_backups()
    if existing:
        try:
            latest_dt = datetime.strptime(existing[0]["created_at"], FMT)
            age_sec = (ref_now - latest_dt).total_seconds()
            if age_sec < hours * 3600:
                return None
        except ValueError:
            pass
    info = db.create_backup()
    chk = db.check_integrity(info["filename"])
    with db.get_conn() as conn:
        db.audit(
            conn,
            None,
            "zamanlanmis_yedek",
            f"{info['filename']} (butunluk={'ok' if chk['ok'] else 'hata'})",
        )
    return {**info, "integrity_ok": chk["ok"]}


_scheduler_started = False
_scheduler_lock = threading.Lock()


def start_backup_scheduler():
    global _scheduler_started
    with _scheduler_lock:
        if _scheduler_started:
            return
        _scheduler_started = True

    def _loop():
        while True:
            time.sleep(60)
            if maintenance.is_active():
                continue
            try:
                result = run_scheduled_backup_if_due()
                if result:
                    logger.info("Zamanlanmış yedek alındı: %s (bütünlük=%s)",
                                result["filename"], result["integrity_ok"])
            except Exception:
                logger.exception("Zamanlanmış yedekleme başarısız")

    t = threading.Thread(target=_loop, name="sayim-auto-backup", daemon=True)
    t.start()


def _validate_sse_token(token: str) -> tuple[bool, int, str]:
    if not token:
        return False, 401, "Oturum gerekli"
    with db.get_conn() as conn:
        row = conn.execute(
            "SELECT u.active, u.must_change_password, u.role, t.expires_at "
            "FROM tokens t JOIN users u ON u.id = t.user_id WHERE t.token = ?",
            (security.hash_token(token),),
        ).fetchone()
    if not row or row["expires_at"] < now_str() or not row["active"]:
        return False, 401, "Oturum geçersiz veya süresi dolmuş"
    if row["must_change_password"]:
        return False, 403, "Önce şifrenizi değiştirmelisiniz"
    if row["role"] not in ("admin", "yetkili"):
        return False, 403, "Bu işlem için yetkiniz yok"
    return True, 200, ""


@app.post("/api/events/ticket")
@login_required("admin", "yetkili")
def create_sse_ticket():
    ticket = events.issue_ticket(g.token, g.user["id"])
    return ok(ticket=ticket, expires_in=int(events.SSE_TICKET_TTL_SEC))


@app.get("/api/events")
def sse_events():
    auth = request.headers.get("Authorization", "")
    token = ""
    if auth.startswith("Bearer "):
        token = auth[7:].strip()
    else:
        if request.args.get("token"):
            return err("Güvenlik gereği token URL parametresiyle taşınamaz; /api/events/ticket kullanın", 401)
        ticket = (request.args.get("ticket") or "").strip()
        if not ticket:
            return err("Oturum gerekli", 401)
        consumed = events.consume_ticket(ticket)
        if not consumed:
            return err("SSE bileti geçersiz, süresi dolmuş veya daha önce kullanılmış", 401)
        token, _ = consumed

    valid, status_code, msg_err = _validate_sse_token(token)
    if not valid:
        return err(msg_err, status_code)

    filter_sid = request.args.get("session_id", type=int)
    once = request.args.get("once") in ("1", "true")

    def _stream():
        with events.subscribe() as q:
            if q is None:
                yield events.format_sse("busy", {"ok": False, "reason": "max_subscribers"})
                return
            yield events.format_sse("connected", {"ok": True, "server_time": now_str()})
            if once:
                while True:
                    try:
                        msg = q.get_nowait()
                    except queue.Empty:
                        break
                    if filter_sid is None or msg.get("session_id") in (None, filter_sid):
                        yield events.format_sse("update", msg, event_id=msg.get("seq"))
                return

            last_auth_check = time.monotonic()
            while True:
                try:
                    msg = q.get(timeout=15.0)
                    now_mono = time.monotonic()
                    if now_mono - last_auth_check >= SSE_TOKEN_RECHECK_SEC:
                        still_ok, _, _ = _validate_sse_token(token)
                        if not still_ok:
                            yield events.format_sse("expired", {"ok": False, "reason": "token_expired"})
                            return
                        last_auth_check = now_mono
                    if filter_sid is None or msg.get("session_id") in (None, filter_sid):
                        yield events.format_sse("update", msg, event_id=msg.get("seq"))
                except queue.Empty:
                    now_mono = time.monotonic()
                    if now_mono - last_auth_check >= SSE_TOKEN_RECHECK_SEC:
                        still_ok, _, _ = _validate_sse_token(token)
                        if not still_ok:
                            yield events.format_sse("expired", {"ok": False, "reason": "token_expired"})
                            return
                        last_auth_check = now_mono
                    yield ": keepalive\n\n"

    return Response(
        stream_with_context(_stream()),
        mimetype="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
        },
    )


@app.get("/api/settings")
@login_required("admin")
def get_settings_route():
    return ok(settings=config.get_editable_settings())


@app.patch("/api/settings")
@login_required("admin")
def update_settings_route():
    data = request.get_json(silent=True) or {}
    try:
        updated = config.update_settings(data)
    except ValueError as e:
        return err(str(e), 400)
    summary = ", ".join(f"{k}={updated[k]}" for k in sorted(data) if k in updated)
    with db.get_conn() as conn:
        db.audit(conn, g.user["id"], "ayarlar_guncellendi", summary[:240])
    return ok(settings=updated)


@app.get("/api/dashboard")
@login_required("admin", "yetkili")
def dashboard():
    session_id = request.args.get("session_id", type=int)
    now_dt = now()
    today_start = now_dt.strftime("%Y-%m-%d") + " 00:00:00"
    since_15m = (now_dt - timedelta(minutes=15)).strftime(FMT)
    today_iso = date.today().isoformat()
    soon_iso = (date.today() + timedelta(days=config.EXPIRY_WARN_DAYS)).isoformat()

    cur_hour = now_dt.replace(minute=0, second=0, microsecond=0)
    start_hour = cur_hour - timedelta(hours=11)

    with db.get_conn() as conn:
        sc = conn.execute(
            "SELECT COUNT(*) AS total, "
            "COALESCE(SUM(CASE WHEN status='acik' THEN 1 ELSE 0 END), 0) AS open_cnt "
            "FROM count_sessions"
        ).fetchone()
        td = conn.execute(
            "SELECT COUNT(*) AS scans, COALESCE(SUM(qty), 0) AS units, "
            "COUNT(DISTINCT user_id) AS active_users "
            "FROM count_items WHERE deleted=0 AND created_at >= ?",
            (today_start,),
        ).fetchone()
        scans_15m = conn.execute(
            "SELECT COUNT(*) FROM count_items WHERE deleted=0 AND created_at >= ?",
            (since_15m,),
        ).fetchone()[0]
        catalog_products = conn.execute("SELECT COUNT(*) FROM products").fetchone()[0]
        active_pharmacies = conn.execute("SELECT COUNT(*) FROM pharmacies WHERE active = 1").fetchone()[0]

        exp = conn.execute(
            "SELECT COALESCE(SUM(CASE WHEN ci.expiry < ? THEN ci.qty ELSE 0 END), 0) AS expired_units, "
            "COALESCE(SUM(CASE WHEN ci.expiry >= ? AND ci.expiry <= ? THEN ci.qty ELSE 0 END), 0) AS near_units "
            "FROM count_items ci "
            "JOIN count_sessions s ON s.id = ci.session_id "
            "WHERE s.status = 'acik' AND ci.deleted = 0 AND ci.expiry IS NOT NULL",
            (today_iso, today_iso, soon_iso),
        ).fetchone()

        open_rows = conn.execute(
            "SELECT s.id, s.name, s.stock_import_id, s.pharmacy_id, "
            "ph.name AS pharmacy_name, ph.district AS pharmacy_district, "
            "i.name AS stock_name, "
            "COUNT(ci.id) AS scans, COALESCE(SUM(ci.qty), 0) AS units, "
            "COUNT(DISTINCT ci.key) AS distinct_products, "
            "COUNT(DISTINCT ci.user_id) AS active_users, "
            "MAX(ci.created_at) AS last_scan "
            "FROM count_sessions s "
            "LEFT JOIN stock_imports i ON i.id = s.stock_import_id "
            "LEFT JOIN pharmacies ph ON ph.id = s.pharmacy_id "
            "LEFT JOIN count_items ci ON ci.session_id = s.id AND ci.deleted = 0 "
            "WHERE s.status = 'acik' "
            "GROUP BY s.id ORDER BY s.id DESC LIMIT 10"
        ).fetchall()

        open_sessions = []
        for r in open_rows:
            item = {
                "id": r["id"],
                "name": r["name"],
                "pharmacy_id": r["pharmacy_id"],
                "pharmacy_name": r["pharmacy_name"],
                "pharmacy_district": r["pharmacy_district"],
                "stock_name": r["stock_name"],
                "scans": r["scans"],
                "units": r["units"],
                "distinct_products": r["distinct_products"],
                "active_users": r["active_users"],
                "last_scan": r["last_scan"],
            }
            imp = r["stock_import_id"]
            if imp:
                sp = conn.execute("SELECT COUNT(*) FROM stock_items WHERE import_id=?", (imp,)).fetchone()[0]
                cs = conn.execute(
                    "SELECT COUNT(DISTINCT ci.key) FROM count_items ci "
                    "JOIN stock_items si ON si.key = ci.key AND si.import_id = ? "
                    "WHERE ci.session_id=? AND ci.deleted=0",
                    (imp, r["id"]),
                ).fetchone()[0]
                item["stock_products"] = sp
                item["counted_of_stock"] = cs
                item["counted_pct"] = round(100.0 * cs / sp, 1) if sp else 0.0
            open_sessions.append(item)

        raw_hourly = {
            r["h"]: (r["scans"], r["units"])
            for r in conn.execute(
                "SELECT strftime('%Y-%m-%d %H', created_at) AS h, "
                "COUNT(*) AS scans, COALESCE(SUM(qty), 0) AS units "
                "FROM count_items WHERE deleted=0 AND created_at >= ? GROUP BY h",
                (start_hour.strftime(FMT),),
            )
        }
        hourly = []
        for idx in range(12):
            hdt = start_hour + timedelta(hours=idx)
            sc_h, un_h = raw_hourly.get(hdt.strftime("%Y-%m-%d %H"), (0, 0))
            hourly.append({"hour": hdt.strftime("%H:00"), "scans": sc_h, "units": un_h})

        if session_id:
            area_rows = conn.execute(
                "SELECT COALESCE(NULLIF(TRIM(ci.area), ''), 'Bölge Belirtilmemiş') AS area, "
                "COUNT(*) AS scans, COALESCE(SUM(ci.qty), 0) AS units "
                "FROM count_items ci "
                "WHERE ci.session_id = ? AND ci.deleted = 0 "
                "GROUP BY area ORDER BY units DESC, scans DESC LIMIT 10",
                (session_id,),
            ).fetchall()
        else:
            area_rows = conn.execute(
                "SELECT COALESCE(NULLIF(TRIM(ci.area), ''), 'Bölge Belirtilmemiş') AS area, "
                "COUNT(*) AS scans, COALESCE(SUM(ci.qty), 0) AS units "
                "FROM count_items ci "
                "JOIN count_sessions s ON s.id = ci.session_id "
                "WHERE s.status = 'acik' AND ci.deleted = 0 "
                "GROUP BY area ORDER BY units DESC, scans DESC LIMIT 10"
            ).fetchall()
        areas = [dict(r) for r in area_rows]

        top_scope = "today"
        top_rows = conn.execute(
            "SELECT u.id, u.username, u.full_name, COUNT(*) AS scans, "
            "COALESCE(SUM(ci.qty), 0) AS units, MAX(ci.created_at) AS last_scan "
            "FROM count_items ci JOIN users u ON u.id = ci.user_id "
            "WHERE ci.deleted = 0 AND ci.created_at >= ? "
            "GROUP BY u.id ORDER BY units DESC, scans DESC LIMIT 10",
            (today_start,),
        ).fetchall()
        if not top_rows:
            top_scope = "open_sessions"
            top_rows = conn.execute(
                "SELECT u.id, u.username, u.full_name, COUNT(*) AS scans, "
                "COALESCE(SUM(ci.qty), 0) AS units, MAX(ci.created_at) AS last_scan "
                "FROM count_items ci "
                "JOIN count_sessions s ON s.id = ci.session_id "
                "JOIN users u ON u.id = ci.user_id "
                "WHERE s.status = 'acik' AND ci.deleted = 0 "
                "GROUP BY u.id ORDER BY units DESC, scans DESC LIMIT 10"
            ).fetchall()
        top_users = [dict(r) for r in top_rows]

    return ok(
        kpis={
            "open_sessions": sc["open_cnt"],
            "total_sessions": sc["total"],
            "scans_today": td["scans"],
            "units_today": td["units"],
            "scans_last_15m": scans_15m,
            "rate_per_min": round(scans_15m / 15.0, 1),
            "active_users_today": td["active_users"],
            "catalog_products": catalog_products,
            "active_pharmacies": active_pharmacies,
            "expired_units": exp["expired_units"],
            "near_expiry_units": exp["near_units"],
        },
        open_sessions=open_sessions,
        hourly=hourly,
        areas=areas,
        top_users=top_users,
        top_users_scope=top_scope,
        network={
            "port": config.PORT,
            "lan_urls": [f"http://{ip}:{config.PORT}" for ip in get_lan_ips()],
        },
        server_time=now_str(),
    )


@app.get("/")
def index():
    return render_template("index.html")


# ---------------------------------------------------------------- modüller
app.config["MAX_CONTENT_LENGTH"] = config.MAX_UPLOAD_MB * 1024 * 1024

from api_stock import bp as stock_bp          # noqa: E402
from api_sessions import bp as sessions_bp    # noqa: E402
from api_count import bp as count_bp          # noqa: E402
from api_report import bp as report_bp        # noqa: E402
from api_products import bp as products_bp    # noqa: E402
from api_pharmacies import bp as pharmacies_bp  # noqa: E402
from api_its import bp as its_bp              # noqa: E402
app.register_blueprint(stock_bp)
app.register_blueprint(sessions_bp)
app.register_blueprint(count_bp)
app.register_blueprint(report_bp)
app.register_blueprint(products_bp)
app.register_blueprint(pharmacies_bp)
app.register_blueprint(its_bp)


# ---------------------------------------------------------------- hata yakalama
@app.errorhandler(404)
def _404(_):
    return err("Bulunamadı", 404)


@app.errorhandler(405)
def _405(_):
    return err("Yöntem desteklenmiyor", 405)


@app.errorhandler(413)
def _413(_):
    return err(f"Dosya çok büyük (en fazla {config.MAX_UPLOAD_MB} MB)", 413)


@app.errorhandler(500)
def _500(e):
    logger.error("İşlenmeyen hata: %s %s", request.method, request.path,
                 exc_info=getattr(e, "original_exception", None) or e)
    detail = ""
    if config.DEBUG_ERRORS:
        orig = getattr(e, "original_exception", None) or e
        detail = f": {type(orig).__name__}: {orig}"
    return err("Sunucu hatası" + detail, 500)


if __name__ == "__main__":
    from logging_setup import configure_logging
    configure_logging(config.LOG_DIR)
    db.init_db()
    logger.info("Sayım sunucusu başlatılıyor (%s:%s)", config.HOST, config.PORT)
    start_backup_scheduler()
    lan_urls = [f"http://{ip}:{config.PORT}" for ip in get_lan_ips()]
    print("=" * 56)
    print(f"  Yerel Erişim : http://127.0.0.1:{config.PORT}")
    for u in lan_urls:
        print(f"  Ağ / Mobil   : {u}")
    print("=" * 56)
    try:
        from waitress import serve
        print(f"Waitress üretim sunucusu başlatılıyor ({config.HOST}:{config.PORT})...")
        serve(app, host=config.HOST, port=config.PORT, threads=config.WAITRESS_THREADS)
    except ImportError:
        app.run(host=config.HOST, port=config.PORT, threaded=True)