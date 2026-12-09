"""Application-level consumed-action identity store."""

from __future__ import annotations


def choice_option_identity(adapted) -> tuple[object, ...] | None:
    """Which concrete choice-panel option does this adapted action click?

    Two panels opened in the same turn both recommend the same sentence
    ("选择我方2号位卡牌"), but they are different buttons. The option entity id
    (and, for choose-one panels, its parent entity id) is the only per-panel
    token available, so it must take part in the consumption identity;
    otherwise the second panel is rejected as ``already_consumed`` forever
    (2026-11-05 logs: four turns stalled this way).

    Actions that do not pick a choice option return ``None`` so their key keeps
    the historic five-field shape.
    """
    action = getattr(adapted, "manual_action", None)
    if action is None:
        return None
    identity = (
        getattr(action, "choice_parent_entity_id", None),
        getattr(action, "choice_entity_id", None),
    )
    if identity == (None, None):
        return None
    return identity


def consumed_key(turn_number, instruction, source_entity_id,
                 target_entity_id, postcondition,
                 choice_identity=None) -> tuple[object, ...]:
    """Canonical consumption key; the single definition both paths share."""
    base = (turn_number, instruction, source_entity_id, target_entity_id,
            postcondition)
    if choice_identity is None:
        return base
    return base + (choice_identity,)


class ConsumedActionStore:
    """Remember which executed recommendation identities were consumed."""

    def __init__(self) -> None:
        self._keys: set[tuple[object, ...]] = set()

    @staticmethod
    def key_for(proposed, adapted) -> tuple[object, ...]:
        return consumed_key(
            proposed.turn_number,
            proposed.normalized_instruction,
            adapted.source_entity_id,
            adapted.target_entity_id,
            getattr(adapted, "postcondition", ""),
            choice_option_identity(adapted),
        )

    def contains(self, key: tuple[object, ...]) -> bool:
        return key in self._keys

    def mark_consumed(self, key: tuple[object, ...]) -> None:
        self._keys.add(key)

    def discard(self, key: tuple[object, ...]) -> None:
        """Forget a consumption mark so a provably-lost action can retry.

        Only used when a pending confirmation timed out with the same
        recommendation still on screen: the click was dropped (for example the
        client was still animating), so replaying it is safe and required to
        avoid stalling the whole turn.
        """
        self._keys.discard(key)


__all__ = ["ConsumedActionStore", "choice_option_identity", "consumed_key"]
