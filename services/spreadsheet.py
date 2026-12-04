"""Excel/CSV okuma-yazma, barkod temizleme, güvenlik doğrulama ve GS1 kanonikleştirme yardımcıları."""
from io import BytesIO
import os
import re
import time
import zipfile
from decimal import Decimal, InvalidOperation

import pandas as pd
from openpyxl import Workbook, load_workbook

import config
import gs1

ALLOWED_EXT = (".xlsx", ".csv")
_TR = str.maketrans("çğıöşüÇĞİÖŞÜ", "cgiosuCGIOSU")
_ILLEGAL_XL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")
MAX_XLSX_UNCOMPRESSED_BYTES = 50 * 1024 * 1024
MAX_XLSX_ENTRIES = 200
MAX_XLSX_COMPRESSION_RATIO = 100
MAX_UPLOAD_ROWS = 100_000


def fold(s) -> str:
    """Metni Türkçe karakterlerden arındırıp küçük harf/rakam biçimine getirir."""
    return re.sub(r"[^a-z0-9]+", " ", str(s).translate(_TR).lower()).strip()


def cell_text(v) -> str:
    """Excel veya pandas hücresini temiz metne çevirir."""
    if v is None:
        return ""
    if isinstance(v, float):
        if pd.isna(v):
            return ""
        if v.is_integer():
            return str(int(v))
    s = str(v).strip()
    return "" if s.lower() in ("nan", "nat", "none") else s


def clean_barcode(v) -> str:
    """Hücredeki barkod metnini bilimsel gösterim ve .0 eklerinden temizler."""
    s = cell_text(v).lstrip("'").replace(" ", "")
    if re.fullmatch(r"\d+(\.\d+)?[eE][+-]?\d+", s):
        try:
            s = format(Decimal(s), "f")
        except InvalidOperation:
            pass
    if re.fullmatch(r"\d+\.0+", s):
        s = s.split(".")[0]
    return s


def validate_xlsx_archive(
    source,
    *,
    max_uncompressed_bytes: int = MAX_XLSX_UNCOMPRESSED_BYTES,
    max_entries: int = MAX_XLSX_ENTRIES,
    max_ratio: int = MAX_XLSX_COMPRESSION_RATIO,
) -> None:
    """XLSX (ZIP) arşivini açmadan önce ZIP-bomb ve aşırı boyut sınırlarını denetler."""
    try:
        zf_ctx = zipfile.ZipFile(source, "r")
    except zipfile.BadZipFile as exc:
        raise ValueError("Geçersiz Excel (.xlsx) arşivi") from exc

    with zf_ctx as zf:
        infos = zf.infolist()
        if len(infos) > max_entries:
            raise ValueError("Excel arşivi çok fazla iç dosya içeriyor")
        total_uncompressed = 0
        for info in infos:
            total_uncompressed += int(info.file_size or 0)
            if total_uncompressed > max_uncompressed_bytes:
                raise ValueError("Excel dosyası güvenlik sınırlarını aşıyor (açılmış boyut çok büyük)")
            comp_size = int(info.compress_size or 0)
            if comp_size > 0 and (info.file_size / comp_size) > max_ratio and info.file_size > 1_048_576:
                raise ValueError("Excel dosyası olağandışı sıkıştırma oranına sahip")


def read_table(path: str) -> pd.DataFrame:
    """Excel (.xlsx) veya CSV dosyasını başlık satırı olmadan DataFrame olarak okur."""
    if path.lower().endswith(".csv"):
        for enc in ("utf-8-sig", "cp1254"):
            try:
                return pd.read_csv(
                    path,
                    header=None,
                    dtype=str,
                    sep=None,
                    engine="python",
                    encoding=enc,
                    keep_default_na=False,
                )
            except UnicodeDecodeError:
                continue
        raise ValueError("CSV kodlaması okunamadı")
    validate_xlsx_archive(path)
    return pd.read_excel(path, header=None, dtype=object, engine="openpyxl")


def cleanup_uploads() -> None:
    """Saklama süresini aşan geçici yükleme dosyalarını temizler."""
    os.makedirs(config.UPLOAD_DIR, exist_ok=True)
    limit = time.time() - config.UPLOAD_KEEP_HOURS * 3600
    for f in os.listdir(config.UPLOAD_DIR):
        p = os.path.join(config.UPLOAD_DIR, f)
        try:
            if os.path.getmtime(p) < limit:
                os.remove(p)
        except OSError:
            pass


def find_upload(file_id: str | None) -> str | None:
    """Verilen file_id'ye karşılık gelen geçici yükleme dosyasını bulur."""
    if not re.fullmatch(r"[0-9a-f]{32}", str(file_id or "")):
        return None
    for ext in ALLOWED_EXT:
        p = os.path.join(config.UPLOAD_DIR, file_id + ext)
        if os.path.exists(p):
            return p
    return None


def sanitize_excel_text(val) -> str:
    """Excel XML için geçersiz denetim karakterlerini temizler (metin değerini korur)."""
    if val is None:
        return ""
    s = str(val).replace(gs1.GS, "<GS>")
    return _ILLEGAL_XL_RE.sub("", s)


def _is_formula_like(text: str) -> bool:
    if not text:
        return False
    if text[:1] in _FORMULA_PREFIXES:
        return True
    stripped = text.lstrip(" \t\r\n")
    return bool(stripped) and stripped[:1] in ("=", "+", "-", "@")


def sanitize_csv_text(val) -> str:
    """CSV formül enjeksiyonunu önlemek için tehlikeli önekli metinlerin başına ' ekler."""
    s = "" if val is None else str(val)
    if _is_formula_like(s):
        return "'" + s
    return s


xl_safe_text = sanitize_csv_text


def append_safe_row(ws, values: list) -> None:
    """Satırı güvenli Excel metni olarak ekler ve tüm metin hücrelerini string türüne sabitler."""
    cleaned = [sanitize_excel_text(v) if isinstance(v, str) else v for v in values]
    ws.append(cleaned)
    for cell in ws[ws.max_row]:
        if isinstance(cell.value, str):
            cell.data_type = "s"


def write_error_report(file_id: str, errors: list[dict]) -> str:
    """Hatalı satırları formül enjeksiyonuna karşı koruyarak Excel dosyasına yazar."""
    os.makedirs(config.UPLOAD_DIR, exist_ok=True)
    wb = Workbook()
    ws = wb.active
    ws.title = "Hatalı Satırlar"
    ws.append(["Excel Satırı", "Barkod", "Neden"])
    for e in errors:
        append_safe_row(ws, [e["row"], e["barcode"], e["reason"]])
    ws.column_dimensions["B"].width = 24
    ws.column_dimensions["C"].width = 50
    path = os.path.join(config.UPLOAD_DIR, f"{file_id}_errors.xlsx")
    wb.save(path)
    return path


def workbook_to_bytes(wb: Workbook) -> BytesIO:
    """OpenPyXL çalışma kitabını başa sarılmış BytesIO akışına yazar."""
    buf = BytesIO()
    wb.save(buf)
    buf.seek(0)
    return buf


def load_xlsx_bytes_readonly(raw_bytes: bytes):
    """Bayt içeriğini ZIP-bomb denetiminden geçirip salt-okunur OpenPyXL kitabı açar."""
    validate_xlsx_archive(BytesIO(raw_bytes))
    return load_workbook(BytesIO(raw_bytes), read_only=True, data_only=True)


def guess_header_row(df, min_text_cols: int = 2, max_scan_rows: int = 20) -> int:
    """İlk satırlar içinde sayısal olmayan en az min_text_cols sütunlu başlık satırını bulur."""
    for i in range(min(max_scan_rows, len(df))):
        vals = [cell_text(x) for x in df.iloc[i]]
        texts = [v for v in vals if v and not re.fullmatch(r"[\d.,\-\s]+", v)]
        if len(texts) >= min_text_cols:
            return i + 1
    return 1


def guess_column_mapping(headers, field_synonyms: dict[str, list[str]]) -> dict[str, int]:
    """Başlık listesinden alan->sütun indeksi eşlemesini tahmin eder."""
    folded = [fold(h) for h in headers]
    mapping: dict[str, int] = {}
    used: set[int] = set()
    for field, syns in field_synonyms.items():
        for i, h in enumerate(folded):
            if i not in used and h in syns:
                mapping[field] = i
                used.add(i)
                break
    for field, syns in field_synonyms.items():
        if field in mapping:
            continue
        for i, h in enumerate(folded):
            if i in used or not h:
                continue
            if any(len(s) >= 4 and s in h for s in syns):
                mapping[field] = i
                used.add(i)
                break
    return mapping


def canonical_gs1(r) -> str:
    """Sayım kaydından standart GS1 karekod dizgisi üretir."""
    if r["raw"]:
        norm = gs1._normalize(r["raw"])
        if norm.startswith("01"):
            return norm
    parts = [f"01{r['key']}21{r['serial']}"]
    has_exp = False
    exp = r["expiry"] or ""
    if len(exp) == 10 and exp[4] == "-" and exp[7] == "-":
        parts.append(f"{gs1.GS}17{exp[2:4]}{exp[5:7]}{exp[8:10]}")
        has_exp = True
    if r["lot"]:
        parts.append(f"{'' if has_exp else gs1.GS}10{r['lot']}")
    return "".join(parts)
