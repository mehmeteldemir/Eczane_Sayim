"""GS1 DataMatrix / EAN ayrıştırıcı.

Çıktı her zaman `key` (GTIN-14 veya iç barkod) içerir; stokla eşleştirme bu anahtarla yapılır.
"""
import calendar
import re
from dataclasses import dataclass, field
from datetime import date

import config

GS = "\x1d"

FIXED = {
    "00": 18, "01": 14, "02": 14, "11": 6, "12": 6, "13": 6,
    "15": 6, "16": 6, "17": 6, "20": 2, "7003": 10,
    **{f"310{d}": 6 for d in range(10)},
}
VARIABLE = {
    "10": 20, "21": 20, "22": 20, "30": 8, "37": 8, "240": 30,
    "241": 30, "242": 6, "250": 30, "251": 30, "253": 30,
    "254": 20, "400": 30, "710": 20, "711": 20, "712": 20,
    "713": 20, "714": 20, "715": 20, "8008": 12,
}
DATE_AIS = {"11", "12", "13", "15", "16", "17"}
PHARMA_FIXED = {"01": 14, "17": 6}
PHARMA_VARIABLE = {"21": 20, "10": 20}
_PHARMA_ALL = ("17", "21", "10")


@dataclass
class ScanResult:
    ok: bool
    raw: str
    kind: str = ""            # ilac | urun | bilinmiyor
    key: str = ""             # GTIN-14 veya iç barkod
    serial: str | None = None
    lot: str | None = None
    expiry: str | None = None   # ISO: YYYY-MM-DD
    warnings: list = field(default_factory=list)
    error: str = ""


def check_digit(body: str) -> int:
    """Kontrol hanesi hariç rakamlar için GS1 kontrol hanesi."""
    total = sum(int(d) * (3 if i % 2 == 0 else 1)
                for i, d in enumerate(reversed(body)))
    return (10 - total % 10) % 10


def valid_gtin(code: str) -> bool:
    return code.isascii() and code.isdigit() and len(code) in (8, 12, 13, 14) and \
        check_digit(code[:-1]) == int(code[-1])


def _read_ai(s, i):
    for n in (2, 3, 4):
        ai = s[i:i + n]
        if ai in FIXED or ai in VARIABLE:
            return ai
    return None


def _valid_var_value(val: str) -> bool:
    """GS1 CSET 82 kapsamında boşluksuz yazdırılabilir ASCII kontrolü."""
    return bool(val) and val.isascii() and all(33 <= ord(ch) <= 126 for ch in val)


def _valid_yymmdd(v):
    if len(v) != 6 or not (v.isascii() and v.isdigit()):
        return False
    yy, mm, dd = int(v[:2]), int(v[2:4]), int(v[4:6])
    if not 1 <= mm <= 12:
        return False
    return dd == 0 or 1 <= dd <= calendar.monthrange(2000 + yy, mm)[1]


def _parse_delimited(s: str) -> dict | None:
    """GS ayırıcısı içeren GS1 dizesini doğrusal olarak ayrıştırır."""
    elems: dict[str, str] = {}
    i = 0
    length = len(s)
    while i < length:
        if s[i] == GS:
            i += 1
            continue
        ai = _read_ai(s, i)
        if not ai or ai in elems:
            return None
        i += len(ai)
        if ai in FIXED:
            n = FIXED[ai]
            val = s[i:i + n]
            if len(val) < n or not (val.isascii() and val.isdigit()):
                return None
            if ai in DATE_AIS and not _valid_yymmdd(val):
                return None
            elems[ai] = val
            i += n
            continue
        end = s.find(GS, i)
        if end == -1:
            end = length
        val = s[i:end]
        if not (1 <= len(val) <= VARIABLE[ai]) or not _valid_var_value(val):
            return None
        elems[ai] = val
        i = end + 1 if end < length else length
    return elems


def _collect_pharma(s: str, i: int, seen: dict, order: tuple, out: list, budget: list) -> None:
    """GS olmadan çekirdek ilaç AI'larıyla (17, 21, 10) geçerli bölmeleri toplar."""
    if budget[0] <= 0 or len(out) >= 64:
        return
    budget[0] -= 1
    length = len(s)
    if i >= length:
        out.append((dict(seen), order))
        return

    ai = s[i:i + 2]
    if ai in seen:
        return

    if ai in PHARMA_FIXED:
        n = PHARMA_FIXED[ai]
        val = s[i + 2:i + 2 + n]
        if len(val) < n or not (val.isascii() and val.isdigit()):
            return
        if ai == "17" and not _valid_yymmdd(val):
            return
        seen[ai] = val
        _collect_pharma(s, i + 2 + n, seen, order + (ai,), out, budget)
        del seen[ai]
        return

    if ai in PHARMA_VARIABLE:
        val_start = i + 2
        limit = min(PHARMA_VARIABLE[ai], length - val_start)
        for n in range(limit, 0, -1):
            nxt = val_start + n
            if nxt < length:
                next_ai = s[nxt:nxt + 2]
                if next_ai not in _PHARMA_ALL or next_ai in seen or next_ai == ai:
                    continue
            val = s[val_start:nxt]
            if not _valid_var_value(val):
                continue
            seen[ai] = val
            _collect_pharma(s, nxt, seen, order + (ai,), out, budget)
            del seen[ai]


def _score_pharma(elems: dict, order: tuple, hints: list) -> tuple:
    """GS olmayan ilaç ayrıştırmasını standart sıra ve uzunluklara göre puanlar."""
    hint_match = 1 if (hints and "21" in elems and len(elems["21"]) in hints) else 0
    if order == ("21", "17", "10"):
        order_tier = 4
    elif order in (("17", "10", "21"), ("17", "21", "10"), ("10", "17", "21")):
        order_tier = 3
    elif len(order) == 2 and "17" in elems:
        order_tier = 2
    elif order in (("21", "10", "17"), ("10", "21", "17")):
        order_tier = 1
    else:
        order_tier = 0

    plausible_exp = 1 if ("17" in elems and 2015 <= 2000 + int(elems["17"][:2]) <= 2050) else 0
    has_21, has_10 = "21" in elems, "10" in elems
    reasonable_lens = 1 if (
        (not has_21 or len(elems["21"]) >= 4) and (not has_10 or len(elems["10"]) >= 3)
    ) else 0
    sn_len = len(elems.get("21", ""))
    lot_len = len(elems.get("10", ""))
    return (hint_match, order_tier, plausible_exp, reasonable_lens, sn_len, -lot_len)


def _parse_pharma_nogs(s: str, hints: list) -> tuple[dict, tuple] | None:
    """GS içermeyen 01... ilaç karekodunda en iyi çekirdek GS1 eşleşmesini seçer."""
    if not s.startswith("01") or len(s) < 16:
        return None
    gtin = s[2:16]
    if not (gtin.isascii() and gtin.isdigit()):
        return None
    if len(s) == 16:
        return {"01": gtin}, ()

    out: list[tuple[dict, tuple]] = []
    _collect_pharma(s, 16, {"01": gtin}, (), out, [2000])
    if not out:
        return None
    best_elems, best_order = max(out, key=lambda item: _score_pharma(item[0], item[1], hints))
    return best_elems, best_order


def _parse(s, i, hints, budget=None):
    """Geri izlemeli ayrıştırma (GS olmayan genel GS1 yedeği). Başarısızsa None döner."""
    if budget is None:
        budget = [2000]
    if budget[0] <= 0:
        return None
    budget[0] -= 1

    if i >= len(s):
        return {}
    if s[i] == GS:
        return _parse(s, i + 1, hints, budget)
    ai = _read_ai(s, i)
    if not ai:
        return None
    i += len(ai)

    if ai in FIXED:
        n = FIXED[ai]
        val = s[i:i + n]
        if len(val) < n or not (val.isascii() and val.isdigit()):
            return None
        if ai in DATE_AIS and not _valid_yymmdd(val):
            return None
        rest = _parse(s, i + n, hints, budget)
        if rest is None or ai in rest:
            return None
        rest[ai] = val
        return rest

    mx = VARIABLE[ai]
    end = s.find(GS, i)
    if end != -1:
        val = s[i:end]
        if not (1 <= len(val) <= mx) or not _valid_var_value(val):
            return None
        candidates = [end - i]
    else:
        remaining = len(s) - i
        limit = min(mx, remaining)
        hint_cands = [h for h in hints if 1 <= h <= limit]
        rest_cands = [n for n in range(limit, 0, -1) if n not in hint_cands]
        preferred = [
            n for n in rest_cands
            if i + n == len(s) or s[i + n:i + n + 2] in ("21", "17", "10", "11")
        ]
        other = [n for n in rest_cands if n not in preferred]
        candidates = hint_cands + preferred + other

    for n in candidates:
        val = s[i:i + n]
        if not _valid_var_value(val):
            continue
        rest = _parse(s, i + n, hints, budget)
        if rest is not None and ai not in rest:
            rest[ai] = val
            return rest
    return None


def normalize_raw(raw: str) -> str:
    """Ham tarama dizesini sembol kimliği, GS takma adları ve parantezli HRI'dan arındırır."""
    s = raw.strip()
    s = re.sub(r"^\][A-Za-z][0-9A-Za-z]", "", s)          # sembol kimliği (]d2 vb.)
    for alias in config.GS_ALIASES:
        s = s.replace(alias, GS)
    s = s.lstrip(GS)
    if s.startswith("("):                                  # (01)...(21)... biçimi
        pairs = re.findall(r"\((\d{2,4})\)(.*?)(?=\(\d{2,4}\)|$)", s)
        s = "".join(
            ai + val.strip() + (GS if ai in VARIABLE else "")
            for ai, val in pairs
        )
        s = s.lstrip(GS)
    return s


_normalize = normalize_raw


def _expiry_iso(yymmdd: str) -> str | None:
    yy, mm, dd = int(yymmdd[:2]), int(yymmdd[2:4]), int(yymmdd[4:6])
    year = 2000 + yy
    if dd == 0:                                            # GS1: gün 00 = ayın son günü
        dd = calendar.monthrange(year, mm)[1]
    try:
        return date(year, mm, dd).isoformat()
    except ValueError:
        return None


def parse_scan(raw: str) -> ScanResult:
    res = ScanResult(ok=False, raw=raw)
    s = _normalize(raw)
    if not s:
        res.error = "Boş okuma"
        return res

    # 1) GS1 DataMatrix
    if (s.startswith("01") and len(s) >= 16) or (GS in s and len(s) >= 16):
        guessed_boundary = False
        if GS in s:
            elems = _parse_delimited(s)
        else:
            pharma_res = _parse_pharma_nogs(s, config.SERIAL_LEN_HINTS)
            if pharma_res is not None:
                elems, order = pharma_res
                guessed_boundary = any(ai in VARIABLE for ai in order[:-1])
            else:
                elems = _parse(s, 0, config.SERIAL_LEN_HINTS)
                guessed_boundary = bool(elems and len(elems) > 2 and ("21" in elems or "10" in elems))
        if elems and "01" in elems:
            gtin = elems["01"]
            if config.ENFORCE_CHECK_DIGIT and not valid_gtin(gtin):
                res.error = "GTIN kontrol hanesi hatalı"
                return res
            res.ok, res.key = True, gtin
            res.serial, res.lot = elems.get("21"), elems.get("10")
            if "17" in elems:
                res.expiry = _expiry_iso(elems["17"])
            res.kind = "ilac" if res.serial else "urun"
            if not valid_gtin(gtin):
                res.warnings.append("GTIN kontrol hanesi tutmuyor")
            if guessed_boundary:
                res.warnings.append("Ayırıcı (GS) yok; seri/LOT sınırı tahmin edildi")
            return res

    # 2) EAN / UPC
    if s.isascii() and s.isdigit() and len(s) in (8, 12, 13, 14):
        if config.ENFORCE_CHECK_DIGIT and not valid_gtin(s):
            res.error = "Barkod kontrol hanesi hatalı"
            return res
        res.ok, res.kind, res.key = True, "urun", s.zfill(14)
        if not valid_gtin(s):
            res.warnings.append("Barkod kontrol hanesi tutmuyor")
        return res

    # 3) İç barkodlar (Code128 vb.)
    if config.ALLOW_ANY_BARCODE and 3 <= len(s) <= 48 and s.isprintable():
        res.ok, res.kind, res.key = True, "urun", s.upper()
        res.warnings.append("Standart dışı barkod")
        return res

    res.error = "Tanınmayan barkod"
    res.kind = "bilinmiyor"
    return res


if __name__ == "__main__":
    def mk(body13):
        return body13 + str(check_digit(body13))

    g = mk("0869954601001")
    cases = {
        "GS ile":     f"01{g}21ABC123{GS}17271231{'10'}LOT9",
        "GS yok":     f"01{g}21ABC123" + "17271231" + "10LOT9",
        "parantezli": f"(01){g}(21)ABC123(17)271200(10)LOT9",
        "sembol id":  "]d2" + f"01{g}21ABC123{GS}17271231",
        "EAN13":      mk("869954601001"),
        "iç barkod":  "ABC-1234",
    }
    for name, c in cases.items():
        r = parse_scan(c)
        print(f"{name:11} -> ok={r.ok} kind={r.kind} key={r.key} "
              f"seri={r.serial} lot={r.lot} skt={r.expiry} uyarı={r.warnings}")
