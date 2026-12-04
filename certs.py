"""HTTPS için yerel kök sertifika otoritesi (Local CA) ve imzalı sunucu sertifikası üretimi."""
import datetime
import ipaddress
import os
import tempfile
import threading

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

_CERT_LOCK = threading.Lock()

RSA_KEY_SIZE = 2048
RSA_PUBLIC_EXPONENT = 65537
CA_VALIDITY_DAYS = 3650
CERT_VALIDITY_DAYS = 365
MAX_LEAF_VALIDITY_DAYS = 397
CA_COMMON_NAME = "Sayim Yerel Kok Sertifikasi"
CERT_COMMON_NAME = "Sayim Yerel Sunucu"
CA_CERT_FILENAME = "sayim_ca.crt"
CA_KEY_FILENAME = "sayim_ca.key"
LOCAL_HOSTNAMES = ("localhost",)
LOCAL_IPS = ("127.0.0.1",)


def ca_cert_path_for(cert_path: str) -> str:
    """Sunucu sertifikasıyla aynı dizindeki kök CA sertifikasının yolunu döner."""
    return os.path.join(os.path.dirname(os.path.abspath(cert_path)), CA_CERT_FILENAME)


def ca_key_path_for(cert_path: str) -> str:
    """Sunucu sertifikasıyla aynı dizindeki kök CA anahtarının yolunu döner."""
    return os.path.join(os.path.dirname(os.path.abspath(cert_path)), CA_KEY_FILENAME)


def ensure_local_ca(ca_cert_path: str, ca_key_path: str) -> tuple[x509.Certificate, object, bool]:
    """Yerel kök CA sertifikası ve anahtarını yükler; yoksa kilit altında üretir."""
    with _CERT_LOCK:
        if os.path.isfile(ca_cert_path) and os.path.isfile(ca_key_path):
            ca_cert = x509.load_pem_x509_certificate(_read_bytes(ca_cert_path))
            ca_key = serialization.load_pem_private_key(_read_bytes(ca_key_path), password=None)
            return ca_cert, ca_key, False

        ca_key = rsa.generate_private_key(public_exponent=RSA_PUBLIC_EXPONENT, key_size=RSA_KEY_SIZE)
        ca_cert = build_ca_certificate(ca_key)
        _write_pem(ca_key_path, _private_key_to_pem(ca_key), is_private=True)
        _write_pem(ca_cert_path, ca_cert.public_bytes(serialization.Encoding.PEM))
        return ca_cert, ca_key, True


def _ca_name_constraints() -> x509.NameConstraints:
    permitted = [
        x509.DNSName("localhost"),
        x509.IPAddress(ipaddress.IPv4Network("127.0.0.0/8")),
        x509.IPAddress(ipaddress.IPv4Network("10.0.0.0/8")),
        x509.IPAddress(ipaddress.IPv4Network("172.16.0.0/12")),
        x509.IPAddress(ipaddress.IPv4Network("192.168.0.0/16")),
    ]
    return x509.NameConstraints(permitted_subtrees=permitted, excluded_subtrees=None)


def build_ca_certificate(ca_key) -> x509.Certificate:
    """Windows, Android ve iOS tarafından güvenilebilecek kısıtlı yerel kök CA sertifikası oluşturur."""
    subject = x509.Name([
        x509.NameAttribute(NameOID.COMMON_NAME, CA_COMMON_NAME),
        x509.NameAttribute(NameOID.ORGANIZATION_NAME, "Sayim Eczane Stok Sistemi"),
    ])
    valid_from = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(minutes=5)
    return (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(ca_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(valid_from)
        .not_valid_after(valid_from + datetime.timedelta(days=CA_VALIDITY_DAYS))
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(_ca_name_constraints(), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=True,
                crl_sign=True,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key()), critical=False)
        .sign(ca_key, hashes.SHA256())
    )


def _cert_matches_ca_and_ips(cert_path: str, ca_cert: x509.Certificate, lan_ips: list[str]) -> bool:
    try:
        loaded = x509.load_pem_x509_certificate(_read_bytes(cert_path))
    except Exception:
        return False
    if loaded.issuer != ca_cert.subject:
        return False
    now_utc = datetime.datetime.now(datetime.timezone.utc)
    if loaded.not_valid_after_utc <= now_utc + datetime.timedelta(days=7):
        return False
    if (loaded.not_valid_after_utc - loaded.not_valid_before_utc).days > MAX_LEAF_VALIDITY_DAYS:
        return False
    try:
        san = loaded.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
        existing_ips = set(san.get_values_for_type(x509.IPAddress))
    except x509.ExtensionNotFound:
        return False
    for ip_text in lan_ips:
        try:
            if ipaddress.ip_address(ip_text) not in existing_ips:
                return False
        except ValueError:
            continue
    return True


def ensure_self_signed_cert(cert_path: str, key_path: str, lan_ips: list[str]) -> bool:
    """Yerel kök CA ile imzalı sunucu sertifikasını hazırlar; güncel ise yeniden üretmez."""
    ca_cert, ca_key, _ = ensure_local_ca(ca_cert_path_for(cert_path), ca_key_path_for(cert_path))
    with _CERT_LOCK:
        if (
            os.path.isfile(cert_path)
            and os.path.isfile(key_path)
            and _cert_matches_ca_and_ips(cert_path, ca_cert, lan_ips)
        ):
            return False

        private_key = rsa.generate_private_key(public_exponent=RSA_PUBLIC_EXPONENT, key_size=RSA_KEY_SIZE)
        certificate = build_certificate(private_key, lan_ips, ca_cert=ca_cert, ca_key=ca_key)
        _write_pem(key_path, _private_key_to_pem(private_key), is_private=True)
        _write_pem(cert_path, certificate.public_bytes(serialization.Encoding.PEM))
        return True


def build_certificate(
    private_key,
    lan_ips: list[str],
    *,
    ca_cert: x509.Certificate | None = None,
    ca_key=None,
) -> x509.Certificate:
    """Verilen anahtar için localhost ve LAN IP'lerini kapsayan sunucu sertifikası üretir."""
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, CERT_COMMON_NAME)])
    issuer = ca_cert.subject if ca_cert is not None else subject
    signing_key = ca_key if ca_key is not None else private_key
    valid_from = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(minutes=5)

    builder = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer)
        .public_key(private_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(valid_from)
        .not_valid_after(valid_from + datetime.timedelta(days=CERT_VALIDITY_DAYS))
        .add_extension(x509.SubjectAlternativeName(_alternative_names(lan_ips)), critical=False)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=False,
                key_encipherment=True,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=False,
                crl_sign=False,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(private_key.public_key()), critical=False)
    )
    if ca_cert is not None:
        builder = builder.add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_cert.public_key()),
            critical=False,
        )
    return builder.sign(signing_key, hashes.SHA256())


def _alternative_names(lan_ips: list[str]) -> list[x509.GeneralName]:
    names: list[x509.GeneralName] = [x509.DNSName(host) for host in LOCAL_HOSTNAMES]
    for ip_text in dict.fromkeys([*LOCAL_IPS, *lan_ips]):
        try:
            names.append(x509.IPAddress(ipaddress.ip_address(ip_text)))
        except ValueError:
            continue
    return names


def _private_key_to_pem(private_key) -> bytes:
    return private_key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.TraditionalOpenSSL,
        serialization.NoEncryption(),
    )


def _read_bytes(path: str) -> bytes:
    with open(path, "rb") as f:
        return f.read()


def _write_pem(path: str, content: bytes, *, is_private: bool = False) -> None:
    target_dir = os.path.dirname(os.path.abspath(path))
    os.makedirs(target_dir, exist_ok=True)
    fd, temporary_path = tempfile.mkstemp(prefix=".cert_", suffix=".tmp", dir=target_dir)
    try:
        if os.name == "posix" and is_private:
            os.chmod(temporary_path, 0o600)
        with os.fdopen(fd, "wb") as pem_file:
            pem_file.write(content)
        os.replace(temporary_path, path)
    except Exception:
        if os.path.exists(temporary_path):
            try:
                os.remove(temporary_path)
            except OSError:
                pass
        raise
