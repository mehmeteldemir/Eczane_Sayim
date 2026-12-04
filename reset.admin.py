import secrets

from werkzeug.security import generate_password_hash

import db

def main() -> None:
    """Yönetici şifresini güvenli rastgele bir değerle sıfırlar ve aktif oturumları sonlandırır."""
    db.init_db()
    pwd = secrets.token_urlsafe(9)

    with db.get_conn() as conn:
        n = conn.execute(
            "UPDATE users SET password_hash=?, must_change_password=1, active=1, "
            "failed_logins=0, locked_until=NULL WHERE username='admin'",
            (generate_password_hash(pwd),),
        ).rowcount
        conn.execute(
            "DELETE FROM tokens WHERE user_id = (SELECT id FROM users WHERE username='admin')"
        )
        db.audit(conn, None, "admin_sifre_sifirlandi", "reset.admin.py")

    if n:
        print("Yeni admin şifresi:", pwd)
    else:
        print("'admin' kullanıcısı bulunamadı")


if __name__ == "__main__":
    main()
