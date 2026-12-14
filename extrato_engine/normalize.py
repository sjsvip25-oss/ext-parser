from __future__ import annotations
import re
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from calendar import monthrange

DATE_FULL_RE = re.compile(r"\b(\d{2})[/.\-](\d{2})[/.\-](\d{2,4})\b")
DATE_SHORT_RE = re.compile(r"\b(\d{2})[/.\-](\d{2})\b")


def normalize_text(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "").replace("\u00a0", " ")).strip()


def upper_description(s: str) -> str:
    return normalize_text(s).upper()


def parse_date(text: str, default_year: int | None = None) -> date | None:
    if not text:
        return None
    m = DATE_FULL_RE.search(text)
    if m:
        d, mo, y = map(int, m.groups())
        if y < 100:
            y += 2000
        try:
            return date(y, mo, d)
        except ValueError:
            return None
    m = DATE_SHORT_RE.search(text)
    if m and default_year:
        d, mo = map(int, m.groups())
        try:
            return date(default_year, mo, d)
        except ValueError:
            return None
    return None


def parse_month_period(text: str) -> tuple[date | None, date | None]:
    # e.g. 01 / 2026
    m = re.search(r"\b(0?[1-9]|1[0-2])\s*/\s*(20\d{2})\b", text)
    if not m:
        return None, None
    month, year = map(int, m.groups())
    return date(year, month, 1), date(year, month, monthrange(year, month)[1])


def parse_money(raw: str) -> Decimal | None:
    if raw is None:
        return None
    s = str(raw).strip().replace("\u00a0", " ")
    if not s:
        return None
    neg = False
    up = s.upper()
    if re.search(r"(^|\s)-\s*(?:R\$\s*)?\d", s) or s.strip().startswith("-"):
        neg = True
    if re.search(r"\(\s*(?:R\$\s*)?[\d.,]+\s*\)", s):
        neg = True
    if re.search(r"\bD\b\s*$", up) or re.search(r"\dD\s*$", up):
        neg = True
    if re.search(r"\(-\)", up):
        neg = True
    if re.search(r"\(\+\)", up) or re.search(r"\bC\b\s*$", up) or re.search(r"\dC\s*$", up):
        # explicit positive; only overrides if no explicit negative marker
        if not ("-" in s or "(" in s and "+" not in s):
            neg = False
    # trailing minus
    if re.search(r"[\d.,]\s*-$", s):
        neg = True

    # find numeric token, preferring one with cents
    nums = re.findall(r"\d{1,3}(?:\.\d{3})*,\d{2}|\d+,\d{2}|\d{1,3}(?:,\d{3})*\.\d{2}|\d+\.\d{2}", s)
    if not nums:
        return None
    token = nums[-1]
    # locale inference per token
    if "," in token and "." in token:
        if token.rfind(",") > token.rfind("."):
            token = token.replace(".", "").replace(",", ".")
        else:
            token = token.replace(",", "")
    elif "," in token:
        token = token.replace(".", "").replace(",", ".")
    else:
        # dot decimal or integer-like
        if token.count(".") > 1:
            token = token.replace(".", "")
    try:
        val = Decimal(token)
    except InvalidOperation:
        return None
    return -val if neg and val != 0 else val


def money_tokens(text: str) -> list[str]:
    # broad, keeps sign/C/D markers where possible
    pattern = re.compile(
        r"(?:[-+]?\s*R\$\s*)?[-+]?\s*\d{1,3}(?:\.\d{3})*,\d{2}\s*(?:[CD]|\(\+\)|\(-\)|-)?"
        r"|(?:[-+]?\s*R\$\s*)?[-+]?\s*\d+,\d{2}\s*(?:[CD]|\(\+\)|\(-\)|-)?"
        r"|(?:[-+]?\s*R\$\s*)?[-+]?\s*\d+(?:\.\d{2})\s*(?:[CD]|-)?",
        re.I,
    )
    return [m.group(0).strip() for m in pattern.finditer(text or "")]


def parse_period(text: str) -> tuple[date | None, date | None]:
    # handles '01/06/2026 a 30/06/2026', 'de ... até ...', 'Entre ... e ...', DD-MM-YYYY
    ds = []
    for m in DATE_FULL_RE.finditer(text or ""):
        d = parse_date(m.group(0))
        if d:
            ds.append(d)
    if len(ds) >= 2:
        return ds[0], ds[1]
    return parse_month_period(text or "")
