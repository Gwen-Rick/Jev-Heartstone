"""Compatibility exports for recommendation models.

Semantic action types live in ``hslegend.domain``. OCR evidence lives in the
legacy adapter package.
"""

from hslegend.adapters.legacy.evidence import OcrEvidence, OcrLine
from hslegend.domain.recommendation import (
    ActionKind,
    ProposedAction,
    SlotRef,
    ValidationResult,
)

__all__ = [
    "ActionKind",
    "OcrEvidence",
    "OcrLine",
    "ProposedAction",
    "SlotRef",
    "ValidationResult",
]
