from __future__ import annotations
from pathlib import Path
import re

# Filename is intentionally the first signal. Content is a fallback so old files
# without the bank name keep working.
FILENAME_ALIASES = [
    ("sisprime", "sisprime"),
    ("pagseguro", "pagseguro"), ("pagbank", "pagseguro"),
    ("stone", "stone"), ("ton ", "stone"), ("ton_", "stone"), ("ton-", "stone"),
    ("sicredi", "sicredi"), ("sicoob", "sicoob"),
    ("santander", "santander"), ("bradesco", "bradesco"),
    ("mercado pago", "mercado_pago"), ("mercadopago", "mercado_pago"),
    ("c6", "c6"), ("cresol", "cresol"),
    ("itau", "itau"), ("itaú", "itau"),
    ("nubank", "nubank"), ("cora", "cora"),
    ("unicred", "unicred"),
    ("banco do brasil", "bb"), ("bb ", "bb"), ("bb-", "bb"), ("bb_", "bb"),
    ("caixa", "caixa"),
]

CONTENT_PATTERNS = [
    (r"PAGSEGURO|PAGBANK", "pagseguro"),
    (r"STONE INSTITUI|TON\b", "stone"),
    (r"SICREDI", "sicredi"),
    (r"SICOOB", "sicoob"),
    (r"SANTANDER", "santander"),
    (r"BRADESCO", "bradesco"),
    (r"MERCADO\s+PAGO", "mercado_pago"),
    (r"C6\s*BANK|BANCO C6", "c6"),
    (r"CRESOL", "cresol"),
    (r"ITA[ÚU]", "itau"),
    (r"NUBANK|NU PAGAMENTOS", "nubank"),
    (r"\bCORA\b", "cora"),
    (r"UNICRED", "unicred"),
    (r"BANCO DO BRASIL|CONSULTAS - EXTRATO DE CONTA CORRENTE", "bb"),
    (r"CAIXA ECON[ÔO]MICA|CAIXA TEM|CEF", "caixa"),
]


def detect_profile(path: str, text: str = "") -> str:
    name = Path(path).name.lower()
    stem = Path(path).stem.lower()
    padded = f" {name} "
    for alias, profile in FILENAME_ALIASES:
        if alias in padded:
            return profile
    # token-aware short names such as "extrato bb.pdf" and "ton.pdf".
    if re.search(r"(^|[^a-z0-9])bb([^a-z0-9]|$)", stem):
        return "bb"
    if re.search(r"(^|[^a-z0-9])ton([^a-z0-9]|$)", stem):
        return "stone"
    up = (text or "").upper()
    # Avoid identifying another bank as Sisprime merely because a PIX
    # counterparty mentions that institution. Require the statement layout.
    if (re.search(r"(?m)^\s*SISPRIME\s*$|(?:CR[ÉE]D|TAR)\s+CBR\s+SISPRIME", up) and "EXTRATO DE CONTA" in up
            and all(h in up for h in ("DOCUMENTO", "HISTÓRICO", "DESCRIÇÃO", "DÉBITO", "CRÉDITO", "SALDO ANTERIOR"))):
        return "sisprime"
    for pattern, profile in CONTENT_PATTERNS:
        if re.search(pattern, up, re.I):
            return profile
    return "generic"
