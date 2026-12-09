"""Card-specific rules used to enumerate legal actions from a live snapshot."""

from dataclasses import dataclass


BOARD_SLOT_LIMIT = 7
COIN_CARD_ID = "GAME_005"
_CUTHUN_BODY = "BE_013"
_CUTHUN_ABILITIES_PER_TURN = 2

# Cards whose text does not reliably identify the target, including variants
# missing from the bundled catalog. Each entry describes targeting only.
_TARGET_RULES = {
    "BE_013t3": "enemy_minion",
    "BE_094": "friendly_minion",
    "CORE_UNG_205": "enemy_character",
    "UNG_205": "enemy_character",
    "CATA_302": "friendly_minion",
    "CORE_CS2_004": "friendly_minion",
    "CS2_004": "friendly_minion",
    "CS2_004_Puzzle": "friendly_minion",
    "VAN_CS2_004": "friendly_minion",
    "BE_228": "enemy_minion",
    "EDR_463a": "enemy_minion_at_most_3_attack",
    "JAIL_941": "friendly_character",
    "JAIL_941t": "enemy_character",
    "CAP_801": "friendly_minion",
    "CAP_804": "friendly_minion",
    "JAIL_446hp": "any_minion",
}


def target_rule(card_id):
    return _TARGET_RULES.get(card_id)


def uses_corpses_instead_of_mana(card_id):
    return card_id in {"JAIL_446hp", "TLC_436"}


def coin_mana_gain(card_id) -> int:
    """Return the temporary mana added by The Coin."""
    text = str(card_id or "")
    return 1 if text == COIN_CARD_ID or "COIN" in text else 0


@dataclass(frozen=True)
class BoardAbility:
    ability_id: str
    name: str
    index: int
    requires_target: bool = False
    requirement: str | None = None


_CUTHUN_ABILITIES = (
    BoardAbility("BE_013t1", "愤怒", 0),
    BoardAbility("BE_013t2", "领域", 1, requirement="other_friendly"),
    BoardAbility("BE_013t3", "凝视", 2, requires_target=True),
    BoardAbility("BE_013t4", "仆从", 3, requirement="free_slot"),
)


def board_ability_options(minion, *, minion_count, board_count):
    if getattr(minion, "card_id", None) != _CUTHUN_BODY:
        return ()
    if getattr(minion, "dormant", False) or getattr(minion, "untouchable", False):
        return ()
    if (getattr(minion, "ability_uses_turn", 0) or 0) >= _CUTHUN_ABILITIES_PER_TURN:
        return ()
    used = getattr(minion, "ability_used", ()) or ()
    return tuple(
        ability for ability in _CUTHUN_ABILITIES
        if ability.index not in used
        and (ability.requirement != "other_friendly" or minion_count > 1)
        and (ability.requirement != "free_slot" or board_count < BOARD_SLOT_LIMIT)
    )


def can_minion_attack(minion) -> bool:
    if getattr(minion, "cant_attack", False):
        return False
    if getattr(minion, "card_id", None) != _CUTHUN_BODY:
        return True
    used = set(getattr(minion, "ability_used", ()) or ())
    return all(ability.index in used for ability in _CUTHUN_ABILITIES)
