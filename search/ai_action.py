"""Candidate action and 1-based slot references shared with DeepSeek planning."""

from collections import namedtuple
from dataclasses import dataclass, field

from src.recommendation_models import ActionKind


AiSlot = namedtuple("AiSlot", ("kind", "owner", "index"), defaults=(None, None))


@dataclass(frozen=True)
class AiAction:
    """Describe an available action before binding it to an execution frame."""

    action: ActionKind
    instruction: str = ""
    source: AiSlot | None = None
    target: AiSlot | None = None
    destination: AiSlot | None = None
    cost: int = 0
    card_type: str | None = None
    choice_name: str | None = None
    choice_card_id: str | None = None
    card_id: str | None = None
    entity_id: str | None = None
    target_entity_id: str | None = None
    card: object | None = field(default=None, compare=False, repr=False)

    @classmethod
    def end_turn(cls) -> "AiAction":
        return cls(ActionKind.END_TURN, "结束回合")

    @property
    def card_name(self) -> str:
        return getattr(self.card, "name", "") or ""

    def __str__(self):
        return self.instruction or self.action.value
