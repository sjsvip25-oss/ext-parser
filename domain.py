"""Typed domain contracts for the normalized statement workflow."""
from __future__ import annotations
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from enum import StrEnum


class BatchStatus(StrEnum):
    CREATED='created'; RECEIVING='receiving'; PROCESSING='processing'; REVIEW='review'
    READY_TO_EXPORT='ready_to_export'; EXPORTED='exported'; FAILED='failed'; CANCELLED='cancelled'

class DocumentStatus(StrEnum):
    UPLOADED='uploaded'; QUEUED='queued'; PROCESSING='processing'; RECONCILED='reconciled'
    REVIEW_REQUIRED='review_required'; INCOMPLETE='incomplete'; FAILED='failed'

BATCH_TRANSITIONS = {
    BatchStatus.CREATED: {BatchStatus.RECEIVING, BatchStatus.CANCELLED},
    BatchStatus.RECEIVING: {BatchStatus.PROCESSING, BatchStatus.FAILED, BatchStatus.CANCELLED},
    BatchStatus.PROCESSING: {BatchStatus.REVIEW, BatchStatus.READY_TO_EXPORT, BatchStatus.FAILED, BatchStatus.CANCELLED},
    BatchStatus.REVIEW: {BatchStatus.PROCESSING, BatchStatus.READY_TO_EXPORT, BatchStatus.FAILED, BatchStatus.CANCELLED},
    BatchStatus.READY_TO_EXPORT: {BatchStatus.EXPORTED, BatchStatus.REVIEW, BatchStatus.CANCELLED},
    BatchStatus.EXPORTED: set(), BatchStatus.FAILED: {BatchStatus.RECEIVING, BatchStatus.CANCELLED},
    BatchStatus.CANCELLED: set(),
}

@dataclass(frozen=True)
class NormalizedTransaction:
    id: str
    document_id: str
    extraction_run_id: str
    source_order: int
    transaction_date: str | None
    original_description: str
    amount: Decimal
    currency: str = 'BRL'
    direction: str = 'unknown'
    source_page: int | None = None
    extraction_origin: str = 'digital_text'

    def __post_init__(self):
        try: amount = Decimal(str(self.amount))
        except (InvalidOperation, TypeError): raise ValueError('Valor monetário inválido.')
        if not amount.is_finite(): raise ValueError('Valor monetário deve ser finito.')
        if self.source_order < 0: raise ValueError('Ordem de origem não pode ser negativa.')
        if self.direction not in {'debit','credit','unknown'}: raise ValueError('Direção inválida.')
        if self.extraction_origin not in {'digital_text','ocr','ai','manual'}: raise ValueError('Origem de extração inválida.')
        object.__setattr__(self, 'amount', amount)


def validate_batch_transition(current: str, target: str) -> None:
    try: current_status, target_status = BatchStatus(current), BatchStatus(target)
    except ValueError: raise ValueError('Status de lote desconhecido.')
    if target_status not in BATCH_TRANSITIONS[current_status]:
        raise ValueError(f'Transição de lote não permitida: {current} → {target}.')
