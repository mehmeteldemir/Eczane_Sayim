import datetime
import ipaddress

from cryptography import x509
from cryptography.hazmat.primitives.asymmetric import rsa

import certs
import server


def test_ensure_self_signed_cert_dosyaYok_sertifikaUretir(tmp_path):
    cert_path = str(tmp_path / "c.pem")
    key_path = str(tmp_path / "k.pem")

    created = certs.ensure_self_signed_cert(cert_path, key_path, ["192.168.1.20"])

    assert created is True
    loaded = x509.load_pem_x509_certificate(open(cert_path, "rb").read())
    san = loaded.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    assert ipaddress.ip_address("192.168.1.20") in san.get_values_for_type(x509.IPAddress)
    assert "localhost" in san.get_values_for_type(x509.DNSName)


def test_ensure_self_signed_cert_dosyalarVar_yenidenUretmez(tmp_path):
    cert_path = str(tmp_path / "c.pem")
    key_path = str(tmp_path / "k.pem")
    certs.ensure_self_signed_cert(cert_path, key_path, [])
    original = open(cert_path, "rb").read()

    created = certs.ensure_self_signed_cert(cert_path, key_path, [])

    assert created is False
    assert open(cert_path, "rb").read() == original


def test_build_certificate_gecersizIp_atlanir():
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)

    certificate = certs.build_certificate(private_key, ["gecersiz-ip"])

    now = datetime.datetime.now(datetime.timezone.utc)
    assert certificate.not_valid_after_utc > now
    san = certificate.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    assert len(san.get_values_for_type(x509.IPAddress)) == 1


def test_build_url_httpsAcik_httpsAdresDoner(monkeypatch):
    monkeypatch.setattr(server.config, "HTTPS_ENABLED", True)
    monkeypatch.setattr(server.config, "PORT", 5000)

    url = server.build_url("10.0.0.5")

    assert url == "https://10.0.0.5:5000"


def test_build_url_httpsKapali_httpAdresDoner(monkeypatch):
    monkeypatch.setattr(server.config, "HTTPS_ENABLED", False)
    monkeypatch.setattr(server.config, "PORT", 5000)

    url = server.build_url("10.0.0.5")

    assert url == "http://10.0.0.5:5000"


def test_local_ca_name_constraints_ve_sertifika_endpoint_guvenligi(tmp_path, monkeypatch):
    import app as flask_app
    import config

    ca_cert_path = str(tmp_path / "sayim_ca.crt")
    ca_key_path = str(tmp_path / "sayim_ca.key")
    ca_cert, _, created = certs.ensure_local_ca(ca_cert_path, ca_key_path)
    assert created is True
    nc = ca_cert.extensions.get_extension_for_class(x509.NameConstraints).value
    assert x509.DNSName("localhost") in nc.permitted_subtrees
    assert ipaddress.IPv4Network("192.168.0.0/16") in [
        sub.value for sub in nc.permitted_subtrees if isinstance(sub, x509.IPAddress)
    ]

    monkeypatch.setattr(config, "HTTPS_ENABLED", False)
    monkeypatch.setattr(config, "SSL_CERT_FILE", str(tmp_path / "sayim_cert.pem"))
    flask_app.app.config["TESTING"] = True
    client = flask_app.app.test_client()
    assert client.get("/sertifika.crt").status_code == 404
