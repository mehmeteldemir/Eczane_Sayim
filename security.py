"""Oturum token'ları ve uygulama gizli anahtarı için güvenlik yardımcıları."""
import hashlib
import os
import secrets
import tempfile

TOKEN_HASH_LENGTH = 64
SECRET_KEY_BYTES = 32
DEFAULT_SECRET_PLACEHOLDER = "degistir-beni"
SECRET_KEY_FILE_NAME = ".secret_key"


def hash_token(token: str) -> str:
    """Token'ın SHA-256 özetini döner; veritabanında yalnızca bu özet saklanır.

    Token'lar yüksek entropili rastgele değerler olduğu için tuzsuz SHA-256 yeterlidir.
    """
    if not token:
        raise ValueError("Token boş olamaz")
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def is_token_hash(value: str) -> bool:
    """Değerin hash_token çıktısı biçiminde olup olmadığını döner."""
    if not value or len(value) != TOKEN_HASH_LENGTH:
        return False
    return all(ch in "0123456789abcdef" for ch in value)


def resolve_secret_key(configured_key: str, storage_dir: str) -> str:
    """Yapılandırılmış anahtarı, yoksa diskte kalıcı saklanan anahtarı döner.

    Anahtar yeniden başlatmalarda değişmesin diye ilk çalıştırmada üretilip dosyaya yazılır.
    """
    if configured_key and configured_key != DEFAULT_SECRET_PLACEHOLDER:
        return configured_key
    key_path = os.path.join(storage_dir, SECRET_KEY_FILE_NAME)
    stored_key = _read_secret_file(key_path)
    if stored_key:
        return stored_key
    return _create_secret_file(key_path)


def _read_secret_file(key_path: str) -> str:
    if not os.path.isfile(key_path):
        return ""
    with open(key_path, encoding="utf-8") as key_file:
        return key_file.read().strip()


def _create_secret_file(key_path: str) -> str:
    new_key = secrets.token_hex(SECRET_KEY_BYTES)
    key_dir = os.path.dirname(os.path.abspath(key_path))
    os.makedirs(key_dir, exist_ok=True)
    fd, temporary_path = tempfile.mkstemp(prefix=".secret_", suffix=".tmp", dir=key_dir)
    try:
        if os.name == "posix":
            os.chmod(temporary_path, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as key_file:
            key_file.write(new_key)
        os.replace(temporary_path, key_path)
    except Exception:
        if os.path.exists(temporary_path):
            try:
                os.remove(temporary_path)
            except OSError:
                pass
        raise
    return new_key
