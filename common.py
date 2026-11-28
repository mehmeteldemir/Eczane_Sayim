from datetime import date, datetime
from functools import wraps
import re

from flask import g, jsonify, request

import db
from security import hash_token

FMT = "%Y-%m-%d %H:%M:%S"
_ISO_DT_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})(?:[T ](\d{2}:\d{2}(?::\d{2})?))?$")


def fmt_date_tr(val):
    """ISO tarih/zaman değerini gg.aa.yyyy (varsa saatle) biçimine çevirir."""
    if not val:
        return ""
    if isinstance(val, datetime):
        return val.strftime("%d.%m.%Y %H:%M:%S")
    if isinstance(val, date):
        return val.strftime("%d.%m.%Y")
    s = str(val).strip()
    m = _ISO_DT_RE.match(s)
    if not m:
        return s
    d_part = f"{m.group(3)}.{m.group(2)}.{m.group(1)}"
    return f"{d_part} {m.group(4)}" if m.group(4) else d_part


def now():
    return datetime.now()


def now_str():
    return now().strftime(FMT)


def err(msg, code=400, /, **extra):
    return jsonify({"ok": False, "error": msg, **extra}), code


def ok(**data):
    return jsonify({"ok": True, **data})


def login_required(*roles, allow_pending=False):
    """Bearer token doğrular. roles boşsa her giriş yapmış kullanıcı geçer.
    allow_pending=True: şifresini değiştirmesi gereken kullanıcıya da izin verir."""
    def deco(fn):
        @wraps(fn)
        def wrapper(*args, **kwargs):
            auth = request.headers.get("Authorization", "")
            if not auth.startswith("Bearer "):
                return err("Oturum gerekli", 401)
            token = auth[7:].strip()
            with db.get_conn() as conn:
                row = conn.execute(
                    "SELECT u.*, t.expires_at FROM tokens t "
                    "JOIN users u ON u.id = t.user_id WHERE t.token = ?",
                    (hash_token(token),)).fetchone()
                if not row or row["expires_at"] < now_str() or not row["active"]:
                    return err("Oturum geçersiz veya süresi dolmuş", 401)
                if row["must_change_password"] and not allow_pending:
                    return err("Önce şifrenizi değiştirmelisiniz", 403)
                if roles and row["role"] not in roles:
                    return err("Bu işlem için yetkiniz yok", 403)
                g.user = dict(row)
                g.token = token
            return fn(*args, **kwargs)
        return wrapper
    return deco