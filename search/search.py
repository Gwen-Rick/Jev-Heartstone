"""Enumerate executable actions from the current Power.log snapshot."""

import re
from time import monotonic
from types import SimpleNamespace
from uuid import uuid4

from ai.card_rules import (
    BOARD_SLOT_LIMIT, board_ability_options, can_minion_attack, target_rule,
    uses_corpses_instead_of_mana,
)
from hslegend.adapters.cards import default_card_semantics
from hslegend.domain import TargetScope
from src.game_state.recommendation_adapter import ordered_board
from src.recommendation_models import ActionKind, ProposedAction, SlotRef

from .ai_action import AiAction, AiSlot


def _hero_powers(state):
    powers = getattr(state, "my_hero_powers", ()) or ()
    if powers:
        return tuple(powers)
    power = getattr(state, "my_hero_power", None)
    return (power,) if power is not None else ()


def _entity_for_slot(state, slot):
    if slot is None:
        return None
    if slot.kind == "hero":
        return getattr(state, "my_hero" if slot.owner == "friendly"
                       else "oppo_hero", None)
    if slot.kind == "hero_power":
        powers = _hero_powers(state)
        if slot.index is None:
            return getattr(state, "my_hero_power", None) or next(iter(powers), None)
        if 1 <= slot.index <= len(powers):
            return powers[slot.index - 1]
        return None
    if slot.index is None or slot.index < 1:
        return None
    try:
        if slot.kind in ("hand", "hand_slot"):
            return state.my_hand_cards[slot.index - 1]
        if slot.kind == "board_slot":
            return ordered_board(state, slot.owner)[slot.index - 1].entity
    except (IndexError, TypeError, ValueError, AttributeError):
        return None
    return None


def _slot_identity(slot):
    if slot is None:
        return ""
    return f"{slot.kind}:{slot.owner or ''}:{slot.index or ''}"


def action_identity_key(state, action):
    """Stable same-turn identity for a source, target, and option."""
    source = _entity_for_slot(state, action.source)
    target = _entity_for_slot(state, action.target)
    source_id = action.entity_id or getattr(source, "entity_id", None)
    target_id = action.target_entity_id or getattr(target, "entity_id", None)
    return (action.action.value,
            str(source_id) if source_id is not None else _slot_identity(action.source),
            str(target_id) if target_id is not None else _slot_identity(action.target),
            action.choice_card_id or "")


def _target_blocked(source, slot, target):
    if target is None or any(getattr(target, flag, False)
                             for flag in ("immune", "untouchable", "dormant")):
        return True
    if slot.owner == "enemy" and getattr(target, "stealth", False):
        return True
    cardtype = getattr(source, "cardtype", None)
    if cardtype == "SPELL":
        return bool(getattr(target, "not_targeted_by_spell", False))
    if cardtype == "HERO_POWER":
        return bool(getattr(target, "not_targeted_by_power", False))
    return False


def _card(card_id):
    return default_card_semantics().get_card(card_id or "")


def _card_label(entity):
    card = _card(getattr(entity, "card_id", None))
    name = (card.name if card else "") or getattr(entity, "name", "")
    return f"（{name}）" if name else ""


def logged_power_option(state, entity_id):
    option = (getattr(state, "power_options", {}) or {}).get(str(entity_id))
    if (option and option.get("option_type") == "POWER"
            and option.get("turn") in (None, getattr(state, "game_num_turns_in_play", None))):
        return option
    return None


def logged_target_slots(state, option, friendly, enemy):
    """Map the client's legal target IDs to slots in the same snapshot."""
    if (not option or option.get("choices")
            or option.get("error") not in ("NONE", "REQ_TARGET_TO_PLAY")):
        return None
    allowed = {str(entity_id) for entity_id, error in option.get("targets", {}).items()
               if error == "NONE"}
    if not allowed:
        return None
    slots = []
    for side, board, hero in (("friendly", friendly, getattr(state, "my_hero", None)),
                             ("enemy", enemy, getattr(state, "oppo_hero", None))):
        if str(getattr(hero, "entity_id", None)) in allowed:
            slots.append(AiSlot("hero", side))
        for index, entry in enumerate(board, 1):
            if entry.kind == "minion" and str(entry.entity.entity_id) in allowed:
                slots.append(AiSlot("board_slot", side, index))
    for index, card in enumerate(getattr(state, "my_hand_cards", ()), 1):
        if str(card.entity_id) in allowed:
            slots.append(AiSlot("hand_slot", "friendly", index))
    return tuple(slots)


def _cost(state, entity):
    card_id = getattr(entity, "card_id", None)
    if uses_corpses_instead_of_mana(card_id):
        option = logged_power_option(state, getattr(entity, "entity_id", None))
        if option and option.get("error") in ("NONE", "REQ_TARGET_TO_PLAY"):
            return 0
        return -1
    try:
        return int(getattr(entity, "current_cost", 0))
    except (TypeError, ValueError):
        return -1


def _target_text(entity, definition):
    text = re.sub(r"<[^>]+>", "", definition.text) if definition else ""
    if getattr(entity, "cardtype", None) == "MINION":
        if "战吼" not in text:
            return ""
        text = text.partition("战吼")[2]
    return text


def _text_target_rule(text):
    if not text:
        return None
    # Ignore secondary sentences when determining whether the first effect
    # chooses a target or affects a fixed, random, or global entity set.
    text = re.split(r"[。！；]", text, maxsplit=1)[0]
    if any(pattern in text for pattern in ("随机", "所有", "每个", "双方")):
        return None
    if "冻结一个敌人" in text:
        return "enemy_character"
    if "一个角色" in text or "任意角色" in text:
        return "any_character"
    if "消灭" in text and "随从" in text:
        if "一个" not in text and "指定" not in text:
            return None
        return "enemy_minion"
    if "沉默" in text and "一个" in text and "随从" in text:
        return "enemy_minion"
    if "敌方随从" in text and ("一个" in text or "指定" in text):
        return "enemy_minion"
    if "友方随从" in text and ("一个" in text or "指定" in text):
        return "friendly_minion"
    if "恢复" in text and "生命值" in text:
        if "一个随从" in text:
            return "friendly_minion"
        if "你的英雄" in text or "我方英雄" in text:
            return None
        return "friendly_character"
    if "造成" in text and "点伤害" in text:
        if "敌方英雄" in text or "你的英雄" in text:
            return None
        if "一个随从" in text:
            return "any_minion"
        if "其他" in text or "相邻" in text:
            return None
        return "enemy_character"
    if "一个随从" in text and re.search(r"(使|选择|指定|复制).*一个随从", text):
        return "friendly_minion"
    return None


_ATTACK_LIMIT = re.compile(
    r"(?:攻击力)?(小于或等于|大于或等于|小于|大于)(\d+)(?:攻击力)?")


def _attack_matches(entity, text, rule):
    if rule == "enemy_minion_at_most_3_attack":
        return getattr(entity, "attack", 0) <= 3
    if "消灭" not in text:
        return True
    match = _ATTACK_LIMIT.search(text)
    if match is None:
        return True
    comparison, limit = match.group(1), int(match.group(2))
    attack = getattr(entity, "attack", 0)
    return {
        "小于或等于": attack <= limit, "大于或等于": attack >= limit,
        "小于": attack < limit, "大于": attack > limit,
    }[comparison]


def _targets(state, source, friendly, enemy):
    option = logged_power_option(state, getattr(source, "entity_id", None))
    logged = logged_target_slots(state, option, friendly, enemy)
    if logged is not None:
        return logged, True
    explicit = getattr(source, "possible_targets", None)
    if explicit:
        return tuple(
            AiSlot(slot.kind, slot.owner, slot.index)
            for slot in explicit
            if not _target_blocked(source, slot, _entity_for_slot(state, slot))
        ), True

    card_id = getattr(source, "card_id", None)
    definition = _card(card_id)
    text = _target_text(source, definition)
    rule = target_rule(card_id) or _text_target_rule(text)
    scope = definition.target_scope if definition else TargetScope.NONE
    if scope is TargetScope.HAND and not re.search(
            r"(?:选择|指定)你?手牌中的|(?:选择|指定)一张[^。]*手牌", text):
        # Some cards automatically modify a card in hand and others open a
        # choice panel. Direct hand targeting requires an explicit selection.
        scope = TargetScope.NONE
    slots = []
    if scope in (TargetScope.HAND, TargetScope.HAND_OR_BOARD):
        source_id = getattr(source, "entity_id", None)
        for index, card in enumerate(getattr(state, "my_hand_cards", ()) or (), 1):
            if card is source or (source_id is not None
                                  and source_id == getattr(card, "entity_id", None)):
                continue
            cardtype = getattr(card, "cardtype", None)
            if definition.target_card_types and cardtype not in definition.target_card_types:
                continue
            if scope is TargetScope.HAND_OR_BOARD and cardtype != "MINION":
                continue
            slots.append(AiSlot("hand_slot", "friendly", index))
        if scope is TargetScope.HAND:
            return tuple(slots), True
        rule = rule or "friendly_minion"
    if rule is None:
        return (), False

    owners = ("friendly", "enemy") if rule.startswith("any") else (rule.split("_")[0],)
    for side in owners:
        for index, entry in enumerate(friendly if side == "friendly" else enemy, 1):
            slot = AiSlot("board_slot", side, index)
            if (entry.kind == "minion" and _attack_matches(entry.entity, text, rule)
                    and not _target_blocked(source, slot, entry.entity)):
                slots.append(slot)
        if rule.endswith("character"):
            slot = AiSlot("hero", side)
            if not _target_blocked(source, slot, _entity_for_slot(state, slot)):
                slots.append(slot)
    return tuple(slots), True


def choice_spell_targets(state, card_id):
    """Return target slots and whether immediate use of the option needs a target."""
    try:
        friendly = ordered_board(state, "friendly")
        enemy = ordered_board(state, "enemy")
    except (AttributeError, TypeError, ValueError):
        return (), True
    card = _card(card_id)
    source = SimpleNamespace(card_id=card_id, cardtype=card.card_type if card else "SPELL")
    return _targets(state, source, friendly, enemy)


def _choose_one_variants(state, source, friendly, enemy):
    definition = _card(getattr(source, "card_id", None))
    for card_id in definition.choose_one_options:
        card = _card(card_id)
        if card is None or not card.name:
            continue
        option = SimpleNamespace(card_id=card_id, cardtype=card.card_type)
        # Hero power targets use hero power restrictions even when the catalog
        # stores the option as a spell token.
        if getattr(source, "cardtype", None) == "HERO_POWER":
            option.cardtype = "HERO_POWER"
        targets, required = _targets(state, option, friendly, enemy)
        for target in targets if required else (None,):
            yield target, card.name, card_id


def _action_variants(state, source, friendly, enemy):
    if default_card_semantics().is_choose_one_card(getattr(source, "card_id", None)):
        yield from _choose_one_variants(state, source, friendly, enemy)
        return
    targets, required = _targets(state, source, friendly, enemy)
    for target in targets if required else (None,):
        yield target, None, None


def _hero_power_actions(state, friendly, enemy, mana):
    powers = _hero_powers(state)
    positions = [default_card_semantics().hero_power_slot(getattr(power, "card_id", None))
                 for power in powers]
    for index, (power, position) in enumerate(zip(powers, positions), 1):
        if len(powers) > 1:
            # A missing position can only be inferred when the other button
            # has a known position. Both powers must point to distinct buttons.
            remaining = positions[:index - 1] + positions[index:]
            if (len(powers) != 2 or position is None and remaining[0] is None
                    or position is not None and position in remaining):
                continue
        cost = _cost(state, power)
        if not 0 <= cost <= mana or getattr(power, "exhausted", False):
            continue
        source = AiSlot("hero_power", "friendly", index if len(powers) > 1 else None)
        for target, name, card_id in _action_variants(state, power, friendly, enemy):
            instruction = f"使用英雄技能{_card_label(power)}"
            if name:
                instruction += f"选择{name}"
            yield AiAction(
                ActionKind.USE_HERO_POWER, instruction, source, target, cost=cost,
                card=power, card_id=getattr(power, "card_id", None),
                entity_id=getattr(power, "entity_id", None), choice_name=name,
                choice_card_id=card_id,
            )


def _board_actions(state, friendly, enemy):
    attackable = [
        (index, entry.entity) for index, entry in enumerate(enemy, 1)
        if entry.kind == "minion" and getattr(entry.entity, "can_be_attacked", True)
        and not getattr(entry.entity, "untouchable", False)
    ]
    taunts = [(index, entity) for index, entity in attackable
              if getattr(entity, "taunt", False)]
    attackers = [
        (AiSlot("board_slot", "friendly", index), entry.entity,
         f"我方{index}号随从{_card_label(entry.entity)}",
         getattr(entry.entity, "can_beat_face", False))
        for index, entry in enumerate(friendly, 1)
        if entry.kind == "minion" and getattr(entry.entity, "can_attack_minion", False)
        and can_minion_attack(entry.entity)
    ]
    hero = getattr(state, "my_hero", None)
    if hero is not None and getattr(hero, "can_attack", False):
        attackers.append((AiSlot("hero", "friendly"), hero, "我方英雄", True))
    for source, attacker, label, can_attack_hero in attackers:
        common = {
            "card": attacker, "card_id": getattr(attacker, "card_id", None),
            "entity_id": getattr(attacker, "entity_id", None),
        }
        for index, entity in taunts or attackable:
            yield AiAction(
                ActionKind.ATTACK, f"{label}攻击敌方{index}号随从{_card_label(entity)}",
                source, AiSlot("board_slot", "enemy", index), **common,
            )
        opponent = getattr(state, "oppo_hero", None)
        if (can_attack_hero and not taunts and opponent is not None
                and getattr(opponent, "can_be_attacked", True)):
            yield AiAction(ActionKind.ATTACK, f"{label}攻击敌方英雄", source,
                           AiSlot("hero", "enemy"), **common)


_HAND_TYPE_NAMES = {
    "MINION": "随从", "SPELL": "法术", "WEAPON": "武器",
    "LOCATION": "地标", "HERO": "英雄牌",
}


def _hand_actions(state, friendly, enemy, mana):
    prepared = getattr(state, "prepared_entity_ids", ()) or ()
    for index, card in enumerate(getattr(state, "my_hand_cards", ()) or (), 1):
        entity_id = getattr(card, "entity_id", None)
        if str(entity_id) in prepared:
            continue
        card_id = getattr(card, "card_id", None)
        cardtype = getattr(card, "cardtype", None)
        source = AiSlot("hand", "friendly", index)
        common = {"card": card, "card_id": card_id, "entity_id": entity_id,
                  "card_type": cardtype}
        cost = _cost(state, card)
        fits_board = (cardtype not in ("MINION", "LOCATION") or len(friendly) < BOARD_SLOT_LIMIT)
        if cardtype in _HAND_TYPE_NAMES and 0 <= cost <= mana and fits_board:
            variants = (_action_variants(state, card, friendly, enemy)
                        if cardtype in ("MINION", "SPELL") else ((None, None, None),))
            for target, name, child in variants:
                instruction = f"打出手牌{index}号{_HAND_TYPE_NAMES[cardtype]}{_card_label(card)}"
                if name:
                    instruction += f"选择{name}"
                yield AiAction(
                    ActionKind.PLAY_CARD, instruction, source, target, cost=cost,
                    choice_name=name, choice_card_id=child, **common,
                )

        definition = _card(card_id)
        text = definition.text if definition else ""
        trade = getattr(card, "tradeable", getattr(card, "is_tradeable", False))
        if trade or (definition and definition.capabilities.trade):
            operation, trade_cost = "交易", 1
        elif "预备" in text:
            operation, trade_cost = "预备", mana
        else:
            continue
        if trade_cost > 0 and trade_cost <= mana:
            yield AiAction(
                ActionKind.TRADE_CARD, f"{operation}手牌{index}号卡牌{_card_label(card)}",
                source, cost=trade_cost, **common,
            )


def _permanent_actions(state, friendly, enemy):
    minion_count = sum(entry.kind == "minion" for entry in friendly)
    for index, entry in enumerate(friendly, 1):
        entity = entry.entity
        source = AiSlot("board_slot", "friendly", index)
        entity_id = getattr(entity, "entity_id", None)
        card_id = getattr(entity, "card_id", None)
        if entry.kind == "location":
            if not getattr(entity, "can_activate", True):
                continue
            targets, required = _targets(state, entity, friendly, enemy)
            for target in targets if required else (None,):
                yield AiAction(
                    ActionKind.USE_LOCATION, f"使用我方{index}号地标{_card_label(entity)}",
                    source, target, card=entity, entity_id=entity_id, card_id=card_id,
                )
            continue

        for ability in board_ability_options(entity, minion_count=minion_count,
                                             board_count=len(friendly)):
            if ability.requires_target:
                option = SimpleNamespace(card_id=ability.ability_id, cardtype="SPELL")
                targets, _ = _targets(state, option, friendly, enemy)
            else:
                targets = (None,)
            for target in targets:
                yield AiAction(
                    ActionKind.USE_MINION_ABILITY,
                    f"使用我方{index}号位{_card_label(entity)}的{ability.name}技能",
                    source, target, card=entity, entity_id=entity_id,
                    card_id=ability.ability_id, card_type="ABILITY",
                    choice_card_id=ability.ability_id,
                )
        if default_card_semantics().is_starship_card(card_id):
            yield AiAction(
                ActionKind.LAUNCH_STARSHIP, f"发射我方{index}号位星舰{_card_label(entity)}",
                source, card=entity, entity_id=entity_id, card_id=card_id,
            )


def candidate_actions(state) -> list[AiAction]:
    """List actions available now using the observed board and hand."""
    if (getattr(state, "discover_choice_count", None) is not None
            or getattr(state, "discover_choice_pending", False)):
        # The planner binds visible panel slots to their entity IDs and uses
        # choice_spell_targets for selections that play a spell immediately.
        return []
    try:
        friendly = ordered_board(state, "friendly")
        enemy = ordered_board(state, "enemy")
    except (AttributeError, TypeError, ValueError):
        return []
    mana = max(0, getattr(state, "my_last_mana", 0) or 0)
    actions = [
        *_board_actions(state, friendly, enemy),
        *_hand_actions(state, friendly, enemy, mana),
        *_hero_power_actions(state, friendly, enemy, mana),
        *_permanent_actions(state, friendly, enemy),
    ]
    blocked = getattr(state, "blocked_action_keys", ()) or ()
    actions = [action for action in actions if action_identity_key(state, action) not in blocked]
    end_turn = AiAction.end_turn()
    if actions or action_identity_key(state, end_turn) in blocked:
        return actions
    return [end_turn]


def _slot_ref(slot):
    return SlotRef(slot.kind, slot.owner, slot.index) if slot is not None else None


def to_proposed(state, action: AiAction) -> ProposedAction:
    """Bind a candidate's slots and entity identities to the current snapshot."""
    revision = getattr(state, "log_revision", 0)
    turn = getattr(state, "game_num_turns_in_play", 0)
    source = _entity_for_slot(state, action.source)
    target = _entity_for_slot(state, action.target)
    name = None
    if action.action == ActionKind.USE_HERO_POWER:
        power = action.card or source
        definition = _card(getattr(power, "card_id", None))
        name = (definition.name if definition else None) or getattr(power, "name", None)
    return ProposedAction(
        action_id=str(uuid4()),
        frame_id=f"deepseek:{turn}:{revision}",
        created_at=monotonic(),
        turn_number=turn,
        log_revision=revision,
        raw_instruction=action.instruction,
        normalized_instruction=action.instruction,
        action=action.action,
        source=_slot_ref(action.source),
        destination=_slot_ref(action.destination),
        target=_slot_ref(action.target),
        entity_id=action.entity_id or getattr(source, "entity_id", None),
        target_entity_id=action.target_entity_id or getattr(target, "entity_id", None),
        source_name=name,
        card_type=action.card_type,
        choice_name=action.choice_name,
        choice_card_id=action.choice_card_id,
        ocr_confidence=1.0,
        semantic_confidence=1.0,
        cost=action.cost,
    )
