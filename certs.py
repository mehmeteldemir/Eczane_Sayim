"""HTTPS için kendinden imzalı (self-signed) sertifika üretimi."""
import datetime
import ipaddress
import os

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

RSA_KEY_SIZE = 2048
RSA_PUBLIC_EXPONENT = 65537
CERT_VALIDITY_DAYS = 825
CERT_COMMON_NAME = "Sayim Yerel Sunucu"
LOCAL_HOSTNAMES = ("localhost",)
LOCAL_IPS = ("127.0.0.1",)


def ensure_self_signed_cert(cert_path: str, key_path: str, lan_ips: list[str]) -> bool:
    """Sertifika ve anahtar yoksa üretir.

    Args:
        cert_path: PEM sertifika dosyasının yolu.
        key_path: PEM özel anahtar dosyasının yolu.
        lan_ips: Sertifikaya alternatif ad (SAN) olarak eklenecek yerel ağ IP'leri.

    Returns:
        Yeni sertifika üretildiyse True, mevcut dosyalar kullanıldıysa False.
    """
    if os.path.isfile(cert_path) and os.path.isfile(key_path):
        return False
    private_key = rsa.generate_private_key(public_exponent=RSA_PUBLIC_EXPONENT, key_size=RSA_KEY_SIZE)
    certificate = build_certificate(private_key, lan_ips)
    _write_pem(key_path, private_key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.TraditionalOpenSSL,
        serialization.NoEncryption(),
    ))
    _write_pem(cert_path, certificate.public_bytes(serialization.Encoding.PEM))
    return True


def build_certificate(private_key, lan_ips: list[str]) -> x509.Certificate:
    """Verilen anahtarla localhost ve LAN IP'lerini kapsayan bir sertifika imzalar."""
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, CERT_COMMON_NAME)])
    valid_from = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(minutes=5)
    return (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(private_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(valid_from)
        .not_valid_after(valid_from + datetime.timedelta(days=CERT_VALIDITY_DAYS))
        .add_extension(x509.SubjectAlternativeName(_alternative_names(lan_ips)), critical=False)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .sign(private_key, hashes.SHA256())
    )


def _alternative_names(lan_ips: list[str]) -> list[x509.GeneralName]:
    names: list[x509.GeneralName] = [x509.DNSName(host) for host in LOCAL_HOSTNAMES]
    for ip_text in dict.fromkeys([*LOCAL_IPS, *lan_ips]):
        try:
            names.append(x509.IPAddress(ipaddress.ip_address(ip_text)))
        except ValueError:
            continue
    return names


def _write_pem(path: str, content: bytes) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    temporary_path = path + ".tmp"
    with open(temporary_path, "wb") as pem_file:
        pem_file.write(content)
    os.replace(temporary_path, path)
