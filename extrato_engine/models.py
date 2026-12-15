from __future__ import annotations
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Optional


@dataclass
class Transaction:
    date: Optional[date]
    description: str
    value: Optional[Decimal]
    document: str = ""
    debit: Optional[Decimal] = None
    credit: Optional[Decimal] = None
    balance: Optional[Decimal] = None
    bank: str = ""
    page: Optional[int] = None
    confidence: float = 1.0
    confidence_label: str = "Alta"
    counterparty: str = ""
    alerts: list[str] = field(default_factory=list)
    raw_text: str = ""
    strategy: str = ""


@dataclass
class Checkpoint:
    date: Optional[date]
    balance: Decimal
    page: Optional[int] = None
    label: str = "Saldo"


@dataclass
class Metadata:
    institution: str = ""
    holder: str = ""
    agency: str = ""
    account: str = ""
    period_start: Optional[date] = None
    period_end: Optional[date] = None
    source_page_numbers: list[int] = field(default_factory=list)
    missing_source_pages: list[int] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


@dataclass
class Validation:
    order: str = "desconhecida"
    total_credits: Decimal = Decimal("0")
    total_debits: Decimal = Decimal("0")
    net: Decimal = Decimal("0")
    high_confidence_count: int = 0
    medium_confidence_count: int = 0
    low_confidence_count: int = 0
    balance_pairs_checked: int = 0
    balance_pairs_closed: int = 0
    daily_checkpoints_checked: int = 0
    daily_checkpoints_closed: int = 0
    warnings: list[str] = field(default_factory=list)

    @property
    def daily_pairs_checked(self) -> int:
        return self.daily_checkpoints_checked

    @property
    def daily_pairs_closed(self) -> int:
        return self.daily_checkpoints_closed


@dataclass
class PageExtraction:
    page_number: int
    source_mode: str
    processing_status: str
    warning: Optional[str] = None
    text: str = ""


@dataclass
class ParseResult:
    source: str
    transactions: list[Transaction]
    checkpoints: list[Checkpoint]
    metadata: Metadata
    validation: Validation
    discarded: list[dict] = field(default_factory=list)
    document_confidence: float = 1.0
    document_confidence_label: str = "Alta"
    pages: list[PageExtraction] = field(default_factory=list)
    profile_name: str = "generic"
    used_generic_fallback: bool = False
