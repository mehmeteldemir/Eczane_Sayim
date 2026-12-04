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


def test_uretim_parola_ozetleme_gucluAlgoritmaKullanir():
    from werkzeug import security as werkzeug_security

    real_fn = getattr(
        werkzeug_security.generate_password_hash,
        "__wrapped__",
        werkzeug_security.generate_password_hash,
    )
    hashed = real_fn("GucluTestSifresi123!")
    assert hashed.startswith(("scrypt:", "pbkdf2:sha256:600000"))


def test_spreadsheet_formul_enjeksiyonu_ve_zip_bomb_korumasi(tmp_path):
    import io
    import zipfile
    from openpyxl import Workbook
    from services.spreadsheet import append_safe_row, sanitize_csv_text, validate_xlsx_archive

    assert sanitize_csv_text("=1+1") == "'=1+1"
    assert sanitize_csv_text("  +CMD") == "'  +CMD"
    assert sanitize_csv_text("\t-1") == "'\t-1"
    assert sanitize_csv_text("Normal") == "Normal"

    wb = Workbook()
    ws = wb.active
    append_safe_row(ws, ["\t=1+1", " =HYPERLINK()", "Normal"])
    assert ws.cell(1, 1).data_type == "s"
    assert ws.cell(1, 2).data_type == "s"
    assert ws.cell(1, 1).value == "\t=1+1"

    # Sahte ZIP-bomb arşivi reddedilmeli
    bomb_buf = io.BytesIO()
    with zipfile.ZipFile(bomb_buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("xl/sharedStrings.xml", "A" * 2_000_000)
    bomb_buf.seek(0)
    with pytest.raises(ValueError, match="güvenlik sınırlarını"):
        validate_xlsx_archive(bomb_buf, max_uncompressed_bytes=1_000_000)


def test_backup_sync_dir_unc_goreceli_ve_webroot_engellenir():
    import config

    for bad_path in (
        r"\\attacker-pc\share",
        "//attacker-pc/share",
        "backups/relative",
        os.path.join(config.BASE_DIR, "static"),
    ):
        with pytest.raises(ValueError):
            config.validate_backup_sync_dir(bad_path)


def test_maintenance_window_drain_timeout_iptal_edilir():
    entered = False
    maintenance.enter_request()
    try:
        with pytest.raises(RuntimeError, match="zamanında tamamlanamadı"):
            with maintenance.maintenance_window(drain_timeout=0.05, exclude_current_request=False):
                entered = True
        assert entered is False
        assert maintenance.is_active() is False
    finally:
        maintenance.exit_request()


def test_sse_evicted_abone_sentinel_alir():
    import queue
    import events

    with events.subscribe(max_queue=1) as q:
        assert q is not None
        q.put_nowait({"seq": 0})
        orig_put = q.put_nowait

        def _reject_msgs(val):
            if val is not events.EVICTED:
                raise queue.Full
            orig_put(val)

        q.put_nowait = _reject_msgs
        events.publish("scan", session_id=1)
        q.put_nowait = orig_put
        items = []
        while not q.empty():
            items.append(q.get_nowait())
        assert events.EVICTED in items
