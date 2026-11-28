"""Excel/CSV okuma-yazma, barkod temizleme ve GS1 kanonikleştirme yardımcıları."""
import os
import re
import time
from decimal import Decimal, InvalidOperation

import pandas as pd
from openpyxl import Workbook

import config
import gs1

ALLOWED_EXT = (".xlsx", ".xlsm", ".csv")
_TR = str.maketrans("çğıöşüÇĞİÖŞÜ", "cgiosuCGIOSU")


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


def read_table(path: str) -> pd.DataFrame:
    """Excel (.xlsx/.xlsm) veya CSV dosyasını başlık satırı olmadan DataFrame olarak okur."""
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


def write_error_report(file_id: str, errors: list[dict]) -> str:
    """Hatalı satırları formül enjeksiyonuna karşı koruyarak Excel dosyasına yazar."""
    os.makedirs(config.UPLOAD_DIR, exist_ok=True)
    wb = Workbook()
    ws = wb.active
    ws.title = "Hatalı Satırlar"
    ws.append(["Excel Satırı", "Barkod", "Neden"])
    for e in errors:
        ws.append([e["row"], e["barcode"], e["reason"]])
        for c in ws[ws.max_row]:
            if isinstance(c.value, str) and c.value[:1] in ("=", "+", "-", "@"):
                c.data_type = "s"
    ws.column_dimensions["B"].width = 24
    ws.column_dimensions["C"].width = 50
    path = os.path.join(config.UPLOAD_DIR, f"{file_id}_errors.xlsx")
    wb.save(path)
    return path


def xl_safe_text(val) -> str:
    """Excel formül enjeksiyonunu önlemek için =/+/-/@ önekli metinlerin başına ' ekler."""
    s = "" if val is None else str(val)
    if s[:1] in ("=", "+", "-", "@"):
        return "'" + s
    return s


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
