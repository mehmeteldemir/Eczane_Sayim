import os

import pytest

import maintenance
import security


def test_hash_token_ayniGirdi_ayniOzetDoner():
    token = "abc123"

    first = security.hash_token(token)
    second = security.hash_token(token)

    assert first == second
    assert security.is_token_hash(first)


def test_hash_token_bosToken_hataFirlatir():
    empty_token = ""

    with pytest.raises(ValueError):
        security.hash_token(empty_token)


def test_is_token_hash_duzMetinToken_falseDoner():
    plain_token = "x" * 43

    result = security.is_token_hash(plain_token)

    assert result is False


def test_resolve_secret_key_yapilandirilmisAnahtar_onuDoner(tmp_path):
    configured = "benim-anahtarim"

    result = security.resolve_secret_key(configured, str(tmp_path))

    assert result == configured
    assert not os.listdir(tmp_path)


def test_resolve_secret_key_varsayilanAnahtar_kaliciAnahtarUretir(tmp_path):
    placeholder = security.DEFAULT_SECRET_PLACEHOLDER

    first = security.resolve_secret_key(placeholder, str(tmp_path))
    second = security.resolve_secret_key(placeholder, str(tmp_path))

    assert first == second
    assert len(first) == security.SECRET_KEY_BYTES * 2


def test_maintenance_window_icIceCagri_hataFirlatir():
    expected_message = "Başka bir bakım"

    with maintenance.maintenance_window():
        with pytest.raises(RuntimeError, match=expected_message):
            with maintenance.maintenance_window():
                pass

    assert maintenance.is_active() is False
