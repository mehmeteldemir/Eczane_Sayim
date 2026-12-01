"""Flask bağımlılığı olmayan saf tarih/saat ve biçimlendirme yardımcıları."""
from datetime import date, datetime
import re

FMT = "%Y-%m-%d %H:%M:%S"
_ISO_DT_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})(?:[T ](\d{2}:\d{2}(?::\d{2})?))?$")


def fmt_date_tr(val) -> str:
    """ISO tarih/zaman değerini gg.aa.yyyy (varsa saatle) biçimine çevirir."""
    if not val:
        return ""
    if isinstance(val, datetime):
        return val.strftime("%d.%m.%Y %H:%M:%S")
    if isinstance(val, date):
        return val.strftime("%d.%m.%Y")
    s = str(val).strip()
    m = _ISO_DT_RE.match(s)
    if not m:
        return s
    d_part = f"{m.group(3)}.{m.group(2)}.{m.group(1)}"
    return f"{d_part} {m.group(4)}" if m.group(4) else d_part


def now() -> datetime:
    """Yerel şimdiki zamanı döner."""
    return datetime.now()


def now_str() -> str:
    """Yerel şimdiki zamanı ISO standart metin biçiminde döner."""
    return now().strftime(FMT)
