"""API bütünleşme testleri için paylaşılan yardımcı fonksiyonlar."""
import gs1


def _make_gtin14(body13: str = "0869954601001") -> str:
    return body13 + str(gs1.check_digit(body13))


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _create_user_and_login(client, admin_token: str, username: str, role: str, new_pw: str = "Pass12345"):
    c = client.post(
        "/api/users",
        headers=_auth(admin_token),
        json={"username": username, "full_name": username.title(), "role": role},
    ).get_json()
    assert c["ok"] is True
    l1 = client.post("/api/login", json={"username": username, "password": c["temp_password"]}).get_json()
    assert l1["ok"] is True
    ch = client.post(
        "/api/me/password",
        headers=_auth(l1["token"]),
        json={"old_password": c["temp_password"], "new_password": new_pw},
    ).get_json()
    assert ch["ok"] is True
    l2 = client.post("/api/login", json={"username": username, "password": new_pw}).get_json()
    assert l2["ok"] is True
    client.delete_cookie("sayim_session")
    client.delete_cookie("sayim_csrf")
    return c["id"], l2["token"]
