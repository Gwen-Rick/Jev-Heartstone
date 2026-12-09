"""Map recommendation slots to identity-bound manual actions."""

from dataclasses import dataclass, replace
import re

from hslegend.adapters.legacy.actions import (
    AssembleChoiceAction, AttackAction, DiscoverChoiceAction, EndTurnAction,
    HeroPowerAction,
    LaunchStarshipAction, PlayCardAction, RefreshAction, SelectTargetAction,
    Target,
    TradeCardAction, UseAbilityAction, UseLocationAction,
)
from hslegend.adapters.legacy.card_queries import (
    ability_requires_target,
    card_name,
    card_text,
    choose_one_card_name,
    choose_one_option_card_ids,
    choose_one_option_card_ids_ordered,
    hand_target_cardtype_mismatch,
    hero_power_slot,
    is_choose_one_card,
    is_friendly_hand_target_card,
    is_hand_or_board_target_card,
    is_old_god_card,
    is_rewind_card,
    is_starship_card,
    skill_index,
    skill_panel,
)
from hslegend.domain import ActionKind, card_names_match, normalize_card_name


class RecommendationStateError(ValueError):
    pass


REWIND_SETTLE_DELAY_SECONDS = 3.0


@dataclass(frozen=True)
class BoardEntry:
    kind: str
    collection_index: int
    entity: object


@dataclass(frozen=True)
class AdaptedAction:
    manual_action: object
    source_entity_id: str | None
    target_entity_id: str | None
    postcondition: str
    # 执行日志用的一句话中文（``describe_adapted`` 生成）：应用层只读这个纯
    # 数据字段，不 import 适配层的动作 DTO（分层约束）。默认空串，旧构造
    # （含测试里的 AdaptedAction(...)）不受影响。
    description: str = ""


# 卡牌类型的中文说法（执行日志用；认不出时写“卡牌”）。
_CARDTYPE_ZH = {
    "SPELL": "法术",
    "MINION": "随从",
    "WEAPON": "武器",
    "LOCATION": "地标",
    "HERO": "英雄",
}


def _name_of(card_id):
    """卡名：卡表认得出就用中文名，认不出退回 card_id 本身。"""
    text = str(card_id or "")
    if not text:
        return ""
    try:
        return card_name(text) or text
    except Exception:
        return text


def _entity_name(entity):
    """实体（场上随从/英雄/手牌）的中文名：优先日志实体名，再查卡表。"""
    name = str(getattr(entity, "name", "") or "")
    if name:
        return name
    return _name_of(getattr(entity, "card_id", None))


def _state_entity_name(state, entity_id):
    """按实体 id 在 state 里找卡名（找不到返回空串，绝不影响日志）。"""
    if state is None or not entity_id:
        return ""
    wanted = str(entity_id)
    try:
        for attr in ("my_hand_cards", "my_minions", "my_locations",
                     "oppo_minions", "oppo_locations"):
            for entity in getattr(state, attr, ()) or ():
                if str(getattr(entity, "entity_id", "")) == wanted:
                    return _entity_name(entity)
        for attr in ("my_hero", "oppo_hero"):
            entity = getattr(state, attr, None)
            if (entity is not None
                    and str(getattr(entity, "entity_id", "")) == wanted):
                return _entity_name(entity)
    except Exception:
        return ""
    return ""


def _target_text(target):
    """Target → 报告里的中文说法（对方英雄 / 我方N号位随从 …）。"""
    if target is None:
        return ""
    side = "对方" if getattr(target, "side", "") == "enemy" else "我方"
    kind = getattr(target, "kind", "")
    index = getattr(target, "index", None)
    if kind == "hero":
        return f"{side}英雄"
    if index is None:
        return f"{side}随从" if kind == "minion" else f"{side}目标"
    if kind == "minion":
        return f"{side}{index + 1}号位随从"
    if kind == "hand":
        return f"{side}{index + 1}号位手牌"
    return f"{side}{index + 1}号位"


def _with_target(text, target):
    """有目标时在动作描述后面补「→ 对方英雄 / 我方N号位随从」。"""
    target_text = _target_text(target)
    return f"{text} → {target_text}" if target_text else text


def describe_adapted(adapted, proposed=None, state=None):
    """把适配后的点击动作写成一句中文（执行日志用）。

    ``proposed`` 用于兜底（认不出动作时退回推荐原文）；``state`` 可选：能按
    实体 id 从日志状态里取到卡名时优先用实体名，取不到退回 card_id。任何字段
    缺失都不抛异常——描述只是日志，绝不能影响执行。
    """
    manual = getattr(adapted, "manual_action", None)
    if isinstance(manual, PlayCardAction):
        label = _CARDTYPE_ZH.get(str(manual.cardtype or ""), "卡牌")
        text = (f"打出{manual.hand_index + 1}号位{label}"
                f"「{_name_of(manual.card_id)}」")
        if manual.gap_index is not None:
            text += f"→ 我方{manual.gap_index + 1}号位"
        return _with_target(text, manual.target)
    if isinstance(manual, AttackAction):
        attacker = manual.attacker
        if getattr(attacker, "kind", "") == "hero":
            source = "我方英雄"
        else:
            source = f"{attacker.index + 1}号位随从"
            name = _state_entity_name(state, adapted.source_entity_id)
            if name:
                source += f"「{name}」"
        return f"{source}攻击 → {_target_text(manual.target)}"
    if isinstance(manual, HeroPowerAction):
        name = (_name_of(manual.card_id)
                or str(getattr(proposed, "source_name", "") or ""))
        text = f"使用英雄技能「{name}」"
        return _with_target(text, manual.target)
    if isinstance(manual, EndTurnAction):
        return "结束回合（点右侧按钮）"
    if isinstance(manual, DiscoverChoiceAction):
        return _with_target(
            f"选择第{manual.choice_index + 1}个选项", manual.target)
    if isinstance(manual, AssembleChoiceAction):
        return f"拼装：选第{manual.choice_index + 1}个部件"
    if isinstance(manual, UseAbilityAction):
        name = str(manual.choice_name or "") or _name_of(manual.card_id)
        source = (f"{manual.source.index + 1}号位随从"
                  if manual.source is not None else "随从")
        text = f"{source}发动技能「{name}」"
        return _with_target(text, manual.target)
    if isinstance(manual, SelectTargetAction):
        return f"选择{_target_text(manual.target)}"
    if isinstance(manual, UseLocationAction):
        text = f"使用{manual.location_index + 1}号位地标"
        return _with_target(text, manual.target)
    if isinstance(manual, LaunchStarshipAction):
        return "发射星舰"
    if isinstance(manual, TradeCardAction):
        return f"交易{manual.hand_index + 1}号位手牌"
    if isinstance(manual, RefreshAction):
        return "刷新酒馆"
    return str(getattr(proposed, "normalized_instruction", "") or "")


def _entity_order_key(entry):
    value = getattr(entry.entity, "entity_id", None)
    try:
        numeric = int(value)
    except (TypeError, ValueError):
        numeric = -1
    return numeric, str(value or "")


def ordered_board(state, side):
    minions = state.my_minions if side == "friendly" else state.oppo_minions
    locations = (getattr(state, "my_locations", []) if side == "friendly"
                 else getattr(state, "oppo_locations", []))
    entries = [BoardEntry("minion", i, entity)
               for i, entity in enumerate(minions)]
    entries.extend(BoardEntry("location", i, entity)
                   for i, entity in enumerate(locations))
    by_position = {}
    for entry in entries:
        position = getattr(entry.entity, "zone_pos", 0)
        if position <= 0:
            raise RecommendationStateError("board_position_unknown")
        previous = by_position.get(position)
        # Rewind leaves the old timeline branch behind with the same zone_pos.
        # The live entity is the later-created one; choose it deterministically.
        if previous is None or _entity_order_key(entry) > _entity_order_key(previous):
            by_position[position] = entry
    return tuple(by_position[position] for position in sorted(by_position))


def board_slot(state, side, one_based_index):
    board = ordered_board(state, side)
    if not 1 <= one_based_index <= len(board):
        raise RecommendationStateError("board_slot_out_of_range")
    return board[one_based_index - 1]


def _snapshot_state(snapshot):
    """Minimal legacy-state view for declarative adaptation tests/consumers."""
    return _StateView(
        game_num_turns_in_play=snapshot.turn_number,
        is_my_turn=snapshot.is_my_turn,
        my_player_id=str(snapshot.my_player.player_id),
        my_hand_cards=[_card_view(card) for card in snapshot.my_player.hand],
        my_minions=[_card_view(card) for card in snapshot.my_player.board],
        my_locations=[],
        oppo_minions=[_card_view(card) for card in snapshot.opponent.board],
        oppo_locations=[],
        my_hero=_card_view(snapshot.my_player.hero) if snapshot.my_player.hero else None,
        oppo_hero=_card_view(snapshot.opponent.hero) if snapshot.opponent.hero else None,
        discover_choice_count=None,
        discover_choice_pending=False,
        general_choice_cards={},
        general_choice_entity_ids={},
        power_options={},
    )


def _card_view(entity):
    return _CardView(
        entity_id=str(entity.entity_id),
        card_id=entity.card_id,
        name="",
        cardtype="",
        zone_pos=entity.zone_pos,
    )


class _CardView:
    def __init__(self, **values):
        self.__dict__.update(values)


class _StateView:
    def __init__(self, **values):
        self.__dict__.update(values)


def adapt_action(proposed, state):
    if proposed.turn_number != state.game_num_turns_in_play:
        raise RecommendationStateError("turn_changed")
    if proposed.action == ActionKind.PLAY_CARD:
        adapted = _adapt_play_card(proposed, state)
        card = state.my_hand_cards[proposed.source.index - 1]
        return _with_choose_one(proposed, state, adapted, card)
    if proposed.action == ActionKind.TRADE_CARD:
        return _adapt_trade_card(proposed, state)
    if proposed.action == ActionKind.USE_HERO_POWER:
        return _adapt_hero_power(proposed, state)
    if proposed.action == ActionKind.ATTACK:
        return _adapt_attack(proposed, state)
    if proposed.action in (ActionKind.USE_ABILITY, ActionKind.USE_MINION_ABILITY):
        return _adapt_use_ability(proposed, state)
    if proposed.action == ActionKind.LAUNCH_STARSHIP:
        return _adapt_starship(
            board_slot(state, "friendly", proposed.source.index))
    if proposed.action == ActionKind.USE_LOCATION:
        entry = board_slot(state, "friendly", proposed.source.index)
        if entry.kind != "location":
            raise RecommendationStateError("source_not_location")
        location = entry.entity
        target = None
        target_id = None
        if proposed.target is not None:
            side = proposed.target.owner
            if side not in {"friendly", "enemy"}:
                raise RecommendationStateError(
                    "location_target_unsupported")
            if proposed.target.kind == "hero":
                hero = (getattr(state, "my_hero", None)
                        if side == "friendly"
                        else getattr(state, "oppo_hero", None))
                if hero is None:
                    raise RecommendationStateError(
                        "location_target_missing")
                target_id = getattr(hero, "entity_id", None)
                target = Target(side, "hero", None, target_id)
            elif proposed.target.kind in {"board_slot", "hand_slot"}:
                hand_only = is_friendly_hand_target_card(location.card_id)
                hand_target = proposed.target.kind == "hand_slot"
                if hand_target and (side != "friendly" or not (
                        hand_only or is_hand_or_board_target_card(location.card_id))):
                    raise RecommendationStateError("location_target_unsupported")
                if side == "friendly" and (hand_target or hand_only):
                    target_index = proposed.target.index - 1
                    if not 0 <= target_index < len(state.my_hand_cards):
                        raise RecommendationStateError(
                            "hand_target_out_of_range")
                    target_card = state.my_hand_cards[target_index]
                    if hand_target_cardtype_mismatch(location.card_id,
                                                     target_card):
                        raise RecommendationStateError(
                            "hand_target_cardtype_mismatch")
                    target_id = getattr(target_card, "entity_id", None)
                    target = Target(
                        "friendly", "hand", target_index, target_id)
                else:
                    target_entry = board_slot(
                        state, side, proposed.target.index)
                    if target_entry.kind != "minion":
                        raise RecommendationStateError("target_not_minion")
                    target_id = getattr(
                        target_entry.entity, "entity_id", None)
                    target = Target(
                        side, "minion", target_entry.collection_index,
                        target_id)
            else:
                raise RecommendationStateError(
                    "location_target_unsupported")
        manual = UseLocationAction(
            entry.collection_index, location.card_id,
            getattr(location, "entity_id", None), target=target)
        return AdaptedAction(manual, getattr(location, "entity_id", None),
                             target_id, "location_changed")
    if proposed.action == ActionKind.SELECT_TARGET:
        return _adapt_select_target(proposed, state)
    if proposed.action == ActionKind.ASSEMBLE_CHOICE:
        if (proposed.source is None
                or proposed.source.kind != "assemble_slot"
                or proposed.source.owner != "friendly"
                or proposed.source.index not in (1, 2, 3, 4)):
            raise RecommendationStateError("assemble_slot_out_of_range")
        observed = getattr(state, "discover_choice_count", None)
        if observed not in (None, 4):
            raise RecommendationStateError("assemble_choice_count_mismatch")
        index = proposed.source.index - 1
        entity_id = (getattr(state, "general_choice_entity_ids", {}) or {}).get(index)
        proposed_entity = getattr(proposed, "entity_id", None)
        card_id = None
        if proposed_entity is not None:
            cards = getattr(state, "general_choice_cards", {}) or {}
            card_id = getattr(proposed, "choice_card_id", None)
            if (observed != 4 or not getattr(state, "general_choice_visible", False)
                    or str(entity_id) != str(proposed_entity)
                    or not card_id or cards.get(index) != card_id):
                raise RecommendationStateError("assemble_choice_changed")
        return AdaptedAction(
            AssembleChoiceAction(index, choice_entity_id=entity_id, choice_card_id=card_id),
            None, None, "discover_panel_resolved" if card_id else "choice_resolved")
    if proposed.action == ActionKind.CHOOSE_DISCOVER:
        choice_count = getattr(state, "discover_choice_count", None)
        if choice_count not in (1, 2, 3, 4):
            if getattr(proposed, "entity_id", None) is not None:
                raise RecommendationStateError("discover_choice_changed")
            return _adapt_choice_target_only(proposed, state)
        if (proposed.source is None
                or proposed.source.kind != "discover_slot"
                or proposed.source.owner != "friendly"
                or not 1 <= proposed.source.index <= choice_count):
            raise RecommendationStateError("discover_slot_out_of_range")
        # 时间线选项由 Power.log 的卡牌 ID 识别。
        choices = getattr(state, "general_choice_cards", {})
        timeline_card_id = None
        if (choice_count == 2 and set(choices) == {0, 1}
                and set(choices.values()) == {"TIME_000ta", "TIME_000tb"}):
            timeline_card_id = choices[proposed.source.index - 1]
        choice_index = proposed.source.index - 1
        target, target_id = _discover_target(proposed, state)
        parent_entity_id, choice_entity_id = _discover_choice_identity(
            proposed, state, choice_index)
        if proposed.entity_id is not None and (
                str(choice_entity_id) != str(proposed.entity_id)
                or choices.get(choice_index) != proposed.choice_card_id
                or not getattr(state, "general_choice_visible", False)):
            raise RecommendationStateError("discover_choice_changed")
        return AdaptedAction(
            DiscoverChoiceAction(
                choice_index, choice_count,
                timeline_card_id=timeline_card_id,
                target=target,
                choice_entity_id=choice_entity_id,
                choice_card_id=proposed.choice_card_id if proposed.entity_id is not None else None,
                choice_parent_entity_id=parent_entity_id),
            None, target_id,
            "discover_panel_resolved" if proposed.entity_id is not None else "choice_resolved")
    if proposed.action == ActionKind.END_TURN:
        return AdaptedAction(EndTurnAction(), None, None, "turn_changed")
    raise RecommendationStateError("unsupported_action")


def _adapt_select_target(proposed, state):
    """选项结算后的「选择对方N号位卡牌/对方英雄」：只点场上目标。

    与 `_discover_target`（选项还没点时一起给出的目标）不同：这时选项面板
    已经关掉，游戏就停在“请选择目标”，点一下目标即可，不需要再点选项、
    也不右键取消。
    """
    target = proposed.target
    if target is None:
        raise RecommendationStateError("select_target_missing")
    side = target.owner
    if side not in {"friendly", "enemy"}:
        raise RecommendationStateError("select_target_unsupported")
    if target.kind == "hero":
        hero = (getattr(state, "my_hero", None) if side == "friendly"
                else getattr(state, "oppo_hero", None))
        if hero is None:
            raise RecommendationStateError("select_target_missing")
        entity_id = getattr(hero, "entity_id", None)
        return AdaptedAction(
            SelectTargetAction(Target(side, "hero", None, entity_id)),
            None, entity_id, "target_selected")
    if target.kind != "board_slot":
        raise RecommendationStateError("select_target_unsupported")
    if side == "friendly" and _choice_panel_in_play(state):
        # 「选择我方N号位随从」原则上只出现在目标阶段；万一选项面板还开着，
        # 宁可不点——面板选项号位与场面号位是两套编号，点错代价更大。
        raise RecommendationStateError("select_target_while_choice_open")
    try:
        entry = board_slot(state, side, target.index)
    except RecommendationStateError as exc:
        raise RecommendationStateError("select_target_out_of_range") from exc
    if entry.kind != "minion":
        raise RecommendationStateError("target_not_minion")
    entity_id = getattr(entry.entity, "entity_id", None)
    return AdaptedAction(
        SelectTargetAction(
            Target(side, "minion", entry.collection_index, entity_id)),
        None, entity_id, "target_selected")


def _choice_panel_in_play(state):
    """发现/选项面板是否还开着（或正在弹出但日志还没 ready）。"""
    if getattr(state, "discover_choice_count", None) in (1, 2, 3, 4):
        return True
    return bool(getattr(state, "discover_choice_pending", False))


def _adapt_choice_target_only(proposed, state):
    """用目标名区分同号位的场上随从与手牌。"""
    source = proposed.source
    if (source is None or source.kind != "discover_slot"
            or source.owner != "friendly" or not source.index):
        raise RecommendationStateError("discover_choice_count_unavailable")
    if _choice_panel_in_play(state):
        raise RecommendationStateError("choice_panel_pending")
    name = getattr(proposed, "target_name", None)
    if not name:
        raise RecommendationStateError("choice_target_unknown")
    index = source.index
    board_entry = None
    try:
        candidate = board_slot(state, "friendly", index)
    except RecommendationStateError:
        candidate = None
    if (candidate is not None and candidate.kind == "minion"
            and _name_matches(name, getattr(candidate.entity, "name", None))):
        board_entry = candidate
    hand_card = None
    hand_index = index - 1
    if 0 <= hand_index < len(getattr(state, "my_hand_cards", [])):
        card = state.my_hand_cards[hand_index]
        if _name_matches(name, getattr(card, "name", None)):
            hand_card = card
    if board_entry is not None and hand_card is not None:
        raise RecommendationStateError("choice_target_ambiguous")
    if board_entry is not None:
        entity_id = getattr(board_entry.entity, "entity_id", None)
        return AdaptedAction(
            SelectTargetAction(
                Target("friendly", "minion", board_entry.collection_index,
                       entity_id)),
            None, entity_id, "target_selected")
    if hand_card is not None:
        entity_id = getattr(hand_card, "entity_id", None)
        return AdaptedAction(
            SelectTargetAction(
                Target("friendly", "hand", hand_index, entity_id)),
            None, entity_id, "target_selected")
    raise RecommendationStateError("choice_target_unknown")


def _discover_target(proposed, state):
    """发现/选项菜单后面还要点目标时（鲍勃「招募随从」→ 对方随从），解析它。

    返回 (Target|None, entity_id|None)。只接受场面随从与英雄两类目标：
    发现菜单之后的目标永远是场上的实体，不会是自己手牌。
    """
    target = proposed.target
    if target is None:
        return None, None
    side = target.owner
    if side not in {"friendly", "enemy"}:
        raise RecommendationStateError("discover_target_unsupported")
    if target.kind == "hero":
        hero = (getattr(state, "my_hero", None) if side == "friendly"
                else getattr(state, "oppo_hero", None))
        if hero is None:
            raise RecommendationStateError("discover_target_missing")
        entity_id = getattr(hero, "entity_id", None)
        return Target(side, "hero", None, entity_id), entity_id
    if target.kind != "board_slot":
        raise RecommendationStateError("discover_target_unsupported")
    try:
        entry = board_slot(state, side, target.index)
    except RecommendationStateError as exc:
        raise RecommendationStateError("discover_target_out_of_range") from exc
    if entry.kind != "minion":
        raise RecommendationStateError("target_not_minion")
    entity_id = getattr(entry.entity, "entity_id", None)
    return Target(side, "minion", entry.collection_index, entity_id), entity_id


def _discover_choice_identity(proposed, state, choice_index):
    """(父实体 id, 选项实体 id)：执行前用它复核"还是原来那批选项"。

    「选择我方N号位卡牌」点的是**通用选择面板**（`discover_choice_count` 只在
    `general_choice_ready` 时才有值），所以面板开着时身份只认
    `general_choice_entity_ids`；`power_options`（英雄技能/抉择牌的 subOption）
    是另一套 UI、id 与通用选择面板并不相同。旧实现先绑 power_options，执行前
    复核时又拿通用选择的 id 去比，恒不相等，于是二选一面板一直判"发现选项已经
    变化"，整回合重试到烧绳（feedback 20261106：德鲁伊/牧师灌注技能）。

    只有通用选择没读到选项 id 时才退回 power_options（保留老的编号发现绑定）。
    取不到 id 时返回 (None, None)：这只是加分项，绝不能让本来能点的选项失败。
    """
    general = getattr(state, "general_choice_entity_ids", {}) or {}
    if general.get(choice_index) is not None:
        return None, general[choice_index]
    name = getattr(proposed, "choice_name", None)
    for parent_id, option in (getattr(state, "power_options", {}) or {}).items():
        choice = (option.get("choices") or {}).get(choice_index)
        if choice is None:
            continue
        if not name or _name_matches(name, choice.get("name")) or _name_matches(
                name, _card_name_of(state, choice.get("card_id"))):
            return parent_id, choice.get("entity_id")
        return None, None
    return None, None


def _card_name_of(state, card_id):
    if not card_id:
        return None
    try:
        from log_state import query_json_dict
        return query_json_dict(card_id)
    except Exception:
        return None


def _with_choose_one(proposed, state, adapted, source):
    """匹配抉择子卡并绑定点击号位。"""
    name = getattr(proposed, "choice_name", None)
    if name is None or source is None:
        return adapted
    card_id = getattr(source, "card_id", None)
    if not is_choose_one_card(card_id):
        # 星舰发射面板也带「选择卡牌」一行（选择卡牌 / 发射星舰），源牌不是抉择牌
        # 就完全不动，保持改动前的行为。
        return adapted
    if (isinstance(adapted.manual_action, PlayCardAction)
            and adapted.manual_action.cardtype not in {"SPELL", "MINION"}):
        raise RecommendationStateError("choose_one_cardtype_unsupported")
    option = getattr(state, "power_options", {}).get(
        getattr(source, "entity_id", None))
    ready = (option is not None and option.get("card_id") == card_id
             and option.get("player") == getattr(state, "my_player_id", None)
             and isinstance(option.get("choices"), dict)
             and set(option["choices"]) == set(range(len(option["choices"])))
             and len(option["choices"]) in (1, 2, 3, 4))
    options = choose_one_option_card_ids_ordered(card_id)
    if not ready and not options:
        raise RecommendationStateError("choose_one_metadata_unavailable")
    if ready:
        choices = option["choices"]
        count = len(choices)
        usable = {index for index, choice in choices.items()
                  if _choice_available(choice)}
        index, _named = _resolve_choice_index(
            name, card_id, choices, usable,
            has_target=proposed.target is not None)
        if index is None:
            raise RecommendationStateError("choose_one_name_not_unique")
        selected_card_id = choices[index].get("card_id")
    else:
        metadata_choices = {
            index: {
                "card_id": child_id,
                "name": card_name(child_id),
                "text": card_text(child_id),
                "error": "NONE",
            }
            for index, child_id in enumerate(options)
        }
        count = len(metadata_choices)
        usable = set(metadata_choices)
        index, _named = _resolve_choice_index(
            name, card_id, metadata_choices, usable,
            has_target=proposed.target is not None)
        if index is None:
            raise RecommendationStateError("choose_one_name_not_unique")
        selected_card_id = options[index]
        choices = metadata_choices

    if count not in (1, 2, 3, 4):
        raise RecommendationStateError("choose_one_options_incomplete")
    if count < 2:
        return adapted
    if ready and index not in usable:
        raise RecommendationStateError("choose_one_option_unavailable")
    print(f"[推荐] 抉择：{card_id} → {index + 1}号位"
          f"（{choices[index].get('name') or '?'}）")
    return replace(adapted, manual_action=replace(
        adapted.manual_action, choose_one=DiscoverChoiceAction(
            index, count,
            choice_entity_id=choices[index].get("entity_id"),
            choice_card_id=selected_card_id,
            choice_parent_entity_id=getattr(source, "entity_id", None))))


def _choice_available(choice):
    """Power.log 当前是否允许选择该选项。"""
    return (choice or {}).get("error") in (None, "NONE")


def _choice_needs_target(choice):
    """这个选项**大概**要不要再点一个目标。

    依据两条，任一条成立即算"要目标"：
      * 日志的 `error` 是 `REQ_TARGET_*` 系列（实测不总出现，所以不够）；
      * 卡面文字里有「使…一个随从」「对一个随从」「消灭一个随从」这类写法
        （选项子卡的 card_id 能查到，见 choose_one.card_text）。

    这个值用于选择尚未明确点名的选项，保留已经明确给出的
    目标行——实测待抉择阶段带目标的选项也可能报 `NONE`（EX1_154a）。
    """
    error = (choice or {}).get("error") or ""
    if error.startswith("REQ_TARGET"):
        return True
    text = (choice or {}).get("text") or ""
    if not text:
        text = card_text((choice or {}).get("card_id"))
    return bool(_CHOICE_TARGET_TEXT.search(text))


# 卡面里"要点一个目标"的写法（`$` 是卡表的伤害占位符，直接吃掉）。
# 「一个」和「随从」之间可能夹着很长的定语（「消灭一个攻击力小于或等于3的随从」
# 中间有 10 个字），所以第二段给 20 字余量；只认「使/对/消灭/沉默/冻结/变形」
# 打头的句式，避免把「随机召唤一个…随从」这种不用点的也算进来。
_CHOICE_TARGET_TEXT = re.compile(
    r"(?:使|对|消灭|沉默|冻结|变形)[^。；\n]{0,8}?一个[^。；\n]{0,20}?"
    r"(?:随从|角色|地标|恶魔|野兽|龙|鱼人|机械)")


def _resolve_choice_index(name, card_id, choices, usable, has_target):
    """选项号位解析：见 `_with_choose_one` 的四档说明。

    返回 (index|None, named)。named=True 表示"给出了明确的选项名"，
    False 表示是靠牌名/号位兜底认出来的。
    """
    wanted = _normalize_choice_name(name)
    # 第 1 档：名字全等。
    exact = [index for index, choice in choices.items()
             if _normalize_choice_name(choice.get("name")) == wanted and wanted]
    if len(exact) == 1:
        return exact[0], True
    if len(exact) > 1:
        # 两个选项同名（实测偶发）：不猜，也不退到牌名兜底。
        return None, False
    # 第 2 档：允许少量字符差异。
    near = [index for index, choice in choices.items()
            if _names_close(wanted, _normalize_choice_name(choice.get("name")))]
    if len(near) == 1:
        return near[0], True
    if len(near) > 1:
        return None, False
    # 只提供了母卡名：只在这批 subOption 确实都是这张卡
    # 的选项时才敢用号位兜底。分流依据是动作是否指定目标——给目标就挑"要目标"
    # 的那个选项，没给就挑"不要目标"的；仍然分不出来就放弃（退回只出牌）。
    source_name = _normalize_choice_name(choose_one_card_name(card_id))
    if not source_name or wanted != source_name:
        return None, False
    if not _all_choices_are_options(card_id, choices):
        return None, False
    return _pick_by_target_need(choices, usable, has_target), False


def _all_choices_are_options(card_id, choices):
    """日志里这批 subOption 是不是全都是 card_id 的选项子卡。

    只有确认面板属于这张卡，才能按号位选。
    """
    family = choose_one_option_card_ids(card_id)
    if not family:
        return False
    card_ids = [choice.get("card_id") for choice in choices.values()]
    return bool(card_ids) and all(
        card_id_ in family for card_id_ in card_ids if card_id_)


def _pick_by_target_need(choices, usable, has_target):
    """按"要不要目标"分流：根据动作是否指定目标，选择符合要求的唯一子卡。

    只在候选唯一时才返回号位；分不出来（含"可点选项一个都不剩"）返回 None，
    由调用方决定拒绝还是退回只出牌。
    """
    if not usable:
        return None
    pool = sorted(usable)
    wanted = [index for index in pool
              if _choice_needs_target(choices[index]) == has_target]
    return wanted[0] if len(wanted) == 1 else None


def _normalize_choice_name(value):
    """Card-name normalization shared with domain semantics."""
    from hslegend.domain import normalize_card_name
    return normalize_card_name(value)


def _names_close(left, right):
    """两个归一化名字是不是"差一两个字"。

    只在长度 ≥3 且编辑距离 ≤1 时算命中：要求长度是为了避免「冰雪绽放」被
    「冰雪」这种截断误命中，限制距离是为了避免把两个不同的选项认成同一个。
    """
    if not left or not right or min(len(left), len(right)) < 3:
        return False
    if left == right:
        return True
    if abs(len(left) - len(right)) > 1:
        return False
    return _edit_distance_at_most_one(left, right)


def _edit_distance_at_most_one(left, right):
    """左右是否只差一个增删改（长度差 ≤1 时用）。"""
    if len(left) == len(right):
        return sum(a != b for a, b in zip(left, right)) <= 1
    shorter, longer = (left, right) if len(left) < len(right) else (right, left)
    index = 0
    skipped = False
    for char in longer:
        if index < len(shorter) and shorter[index] == char:
            index += 1
            continue
        if skipped:
            return False
        skipped = True
    return True


def _friendly_hand_target_choice(proposed, state, source_index, card):
    """校验手牌目标的号位、牌种和实体身份。"""
    target = proposed.target
    if (target is None or target.owner != "friendly"
            or target.kind not in {"hand_slot", "board_slot"}):
        return None
    hand_only = is_friendly_hand_target_card(card.card_id)
    if not hand_only and (target.kind != "hand_slot"
                         or not is_hand_or_board_target_card(card.card_id)):
        return None
    target_index = target.index - 1
    if not 0 <= target_index < len(state.my_hand_cards):
        raise RecommendationStateError("hand_target_out_of_range")
    if target_index == source_index:
        raise RecommendationStateError("hand_target_is_source")
    target_card = state.my_hand_cards[target_index]
    if hand_target_cardtype_mismatch(card.card_id, target_card):
        raise RecommendationStateError("hand_target_cardtype_mismatch")
    entity_id = getattr(target_card, "entity_id", None)
    wanted = getattr(proposed, "target_entity_id", None)
    if wanted is not None and str(entity_id) != str(wanted):
        raise RecommendationStateError("hand_target_changed")
    return Target("friendly", "hand", target_index,
                  entity_id)


def _name_matches(candidate_name, observed_name):
    """按卡名的规范化规则比较两个名字。"""
    return card_names_match(candidate_name, observed_name)


def _adapt_play_card(proposed, state):
    index = proposed.source.index - 1
    if not 0 <= index < len(state.my_hand_cards):
        raise RecommendationStateError("hand_slot_out_of_range")
    card = state.my_hand_cards[index]
    gap = None
    manual_target = None
    target_id = None
    if card.cardtype in {"MINION", "LOCATION"}:
        board_count = len(ordered_board(state, "friendly"))
        gap = (board_count if proposed.destination is None
               else proposed.destination.index - 1)
        if not 0 <= gap <= board_count:
            raise RecommendationStateError("minion_destination_out_of_range")
    if proposed.target is not None:
        hand_target = _friendly_hand_target_choice(proposed, state, index, card)
        if hand_target is not None:
            target_id = hand_target.entity_id
            manual_target = hand_target
        elif proposed.card_type in {"SPELL", "MINION"}:
            target_error = ("spell_target" if proposed.card_type == "SPELL"
                            else "minion_target")
            if proposed.target.owner not in {"friendly", "enemy"}:
                raise RecommendationStateError(f"{target_error}_unsupported")
            if proposed.target.kind == "hero":
                hero = (getattr(state, "my_hero", None)
                        if proposed.target.owner == "friendly"
                        else getattr(state, "oppo_hero", None))
                if hero is None:
                    raise RecommendationStateError(f"{target_error}_missing")
                target_id = getattr(hero, "entity_id", None)
                manual_target = Target(
                    proposed.target.owner, "hero", None, target_id)
            elif proposed.target.kind == "board_slot":
                target = board_slot(
                    state, proposed.target.owner, proposed.target.index)
                if target.kind != "minion":
                    raise RecommendationStateError("target_not_minion")
                target_id = getattr(target.entity, "entity_id", None)
                manual_target = Target(
                    proposed.target.owner, "minion",
                    target.collection_index, target_id)
            else:
                raise RecommendationStateError(f"{target_error}_unsupported")
        else:
            raise RecommendationStateError("targeted_action_unsupported")
    manual = PlayCardAction(
        index, card.card_id, card.cardtype, gap_index=gap,
        target=manual_target,
        hand_entity_id=getattr(card, "entity_id", None),
        settle_delay_seconds=(REWIND_SETTLE_DELAY_SECONDS
                              if is_rewind_card(card.card_id) else 0.0))
    return AdaptedAction(
        manual, getattr(card, "entity_id", None), target_id,
                         "hand_card_left")


def _adapt_trade_card(proposed, state):
    index = proposed.source.index - 1
    if not 0 <= index < len(state.my_hand_cards):
        raise RecommendationStateError("hand_slot_out_of_range")
    card = state.my_hand_cards[index]
    entity_id = getattr(card, "entity_id", None)
    manual = TradeCardAction(
        index, card.card_id, card.cardtype, hand_entity_id=entity_id)
    # 预备（卡面含「预备」）把卡牌拖进牌库后马上回到手牌，「手牌离开」永远
    # 不成立——按旧判定会误报 result_not_confirmed 然后重试。预备会消耗全部
    # 剩余法力，改用「法力/手牌变动」判定；交易仍走「手牌离开」。
    is_tempt = (
        str(getattr(proposed, "normalized_instruction", "") or "")
        .startswith("预备")
        or "预备" in card_text(card.card_id)
    )
    postcondition = "tempt_mana_spent" if is_tempt else "hand_card_left"
    return AdaptedAction(manual, entity_id, None, postcondition)


def _adapt_hero_power(proposed, state):
    powers = list(getattr(state, "my_hero_powers", None) or ())
    if not powers:
        fallback = getattr(state, "my_hero_power", None)
        if fallback is not None:
            powers = [fallback]
    if not powers:
        raise RecommendationStateError("hero_power_missing")
    source = getattr(proposed, "source", None)
    source_index = getattr(source, "index", None)
    entity_id = getattr(proposed, "entity_id", None)
    source_name = getattr(proposed, "source_name", None)
    if source_index is not None:
        if not 1 <= source_index <= len(powers):
            raise RecommendationStateError("hero_power_changed")
        power = powers[source_index - 1]
    elif entity_id is not None:
        power = next((item for item in powers
                      if str(getattr(item, "entity_id", None)) == str(entity_id)), None)
        if power is None:
            raise RecommendationStateError("hero_power_changed")
    elif source_name:
        matches = [
            power for power in powers
            if card_names_match(source_name, card_name(
                getattr(power, "card_id", None)))
        ]
        if not matches:
            raise RecommendationStateError("hero_power_name_unknown")
        if len(matches) != 1:
            raise RecommendationStateError("hero_power_name_not_unique")
        power = matches[0]
    elif len(powers) == 1:
        power = powers[0]
    else:
        raise RecommendationStateError("hero_power_name_required")

    if entity_id is not None and str(getattr(power, "entity_id", None)) != str(entity_id):
        raise RecommendationStateError("hero_power_changed")
    card_id = getattr(power, "card_id", None)
    slot = hero_power_slot(card_id)
    if slot is not None:
        slot_name = slot.value
    elif len(powers) == 1:
        slot_name = "primary"
    elif len(powers) == 2:
        other = next(item for item in powers if item is not power)
        other_slot = hero_power_slot(getattr(other, "card_id", None))
        if other_slot is None:
            raise RecommendationStateError("hero_power_slot_unknown")
        slot_name = "primary" if other_slot.value == "secondary" else "secondary"
    else:
        raise RecommendationStateError("hero_power_slot_unknown")
    target = None
    target_id = None
    if proposed.target is not None:
        side = proposed.target.owner
        if side not in {"friendly", "enemy"}:
            raise RecommendationStateError("hero_power_target_unsupported")
        if proposed.target.kind == "hero":
            hero = (getattr(state, "my_hero", None)
                    if side == "friendly"
                    else getattr(state, "oppo_hero", None))
            if hero is None:
                raise RecommendationStateError("hero_power_target_missing")
            target_id = getattr(hero, "entity_id", None)
            target = Target(side, "hero", None, target_id)
        elif proposed.target.kind == "board_slot":
            entry = board_slot(state, side, proposed.target.index)
            if entry.kind != "minion":
                raise RecommendationStateError("target_not_minion")
            target_id = getattr(entry.entity, "entity_id", None)
            target = Target(
                side, "minion", entry.collection_index, target_id)
        else:
            raise RecommendationStateError("hero_power_target_unsupported")
    adapted = AdaptedAction(
        HeroPowerAction(
            target=target,
            card_id=card_id,
            hero_power_entity_id=getattr(power, "entity_id", None),
            hero_power_slot=slot_name,
        ),
        getattr(power, "entity_id", None), target_id,
        "hero_power_changed")
    return _with_choose_one(proposed, state, adapted, power)


def _adapt_starship(source):
    """明确发射指令（「发射N号位星舰」）：只认带 STARSHIP 机制的卡。"""
    if source.kind != "minion" or not is_starship_card(
            getattr(source.entity, "card_id", None)):
        raise RecommendationStateError("source_not_starship")
    source_id = getattr(source.entity, "entity_id", None)
    return AdaptedAction(
        LaunchStarshipAction(
            source.collection_index, source.entity.card_id, source_id),
        source_id, None, "starship_launched")


def _adapt_use_ability(proposed, state):
    """用卡表里的面板顺序定位技能，并校验目标。"""
    source = proposed.source
    if (source is None or source.kind != "board_slot"
            or source.owner != "friendly"):
        raise RecommendationStateError("ability_source_unsupported")
    try:
        entry = board_slot(state, "friendly", source.index)
    except RecommendationStateError as exc:
        raise RecommendationStateError("ability_source_out_of_range") from exc
    if entry.kind != "minion":
        raise RecommendationStateError("ability_source_not_minion")
    card_id = getattr(entry.entity, "card_id", None)
    panel = skill_panel(card_id)
    if not panel:
        # 卡表里没记录过这张卡的面板顺序：不知道 1~4 号位是什么就绝不点。
        if is_old_god_card(card_id):
            print(f"[推荐] 古神技能面板还没适配这张卡（{card_id}），本次不点；"
                  f"需要在 rules/card_rules.json 里补一条 ability_panel。")
        raise RecommendationStateError("ability_card_unknown")
    index = None
    choice_card_id = getattr(proposed, "choice_card_id", None)
    if choice_card_id:
        # 动作优先使用技能子卡 ID（BE_013t1..t4），按面板顺序反查下标，
        # 不依赖「愤怒/领域/凝视」这类短名与卡名的模糊匹配。
        index = next(
            (slot for slot, (_name, child) in enumerate(panel)
             if child == choice_card_id),
            None,
        )
    if index is None:
        index = skill_index(card_id, getattr(proposed, "choice_name", None))
    if index is None:
        raise RecommendationStateError("ability_option_unknown")
    requires_target = ability_requires_target(card_id, index)
    if requires_target and proposed.target is None:
        raise RecommendationStateError("ability_target_required")
    if not requires_target and proposed.target is not None:
        raise RecommendationStateError("ability_target_unexpected")
    target = None
    target_id = None
    if requires_target:
        target, target_id = _ability_target(proposed.target, state)
    source_id = getattr(entry.entity, "entity_id", None)
    print(f"[推荐] 古神技能：{card_id} → {index + 1}号位"
          f"（{panel[index][0]}）")
    return AdaptedAction(
        UseAbilityAction(
            source=Target("friendly", "minion", entry.collection_index,
                          source_id),
            card_id=card_id,
            choice_index=index,
            choice_count=len(panel),
            choice_name=panel[index][0],
            target=target,
        ),
        source_id, target_id, "ability_used")


def _ability_target(target, state):
    """技能自带的目标：只接受场上随从与英雄（技能不会让你点自己手牌）。"""
    side = target.owner
    if side not in {"friendly", "enemy"}:
        raise RecommendationStateError("ability_target_unsupported")
    if target.kind == "hero":
        hero = (getattr(state, "my_hero", None) if side == "friendly"
                else getattr(state, "oppo_hero", None))
        if hero is None:
            raise RecommendationStateError("ability_target_missing")
        entity_id = getattr(hero, "entity_id", None)
        return Target(side, "hero", None, entity_id), entity_id
    if target.kind != "board_slot":
        raise RecommendationStateError("ability_target_unsupported")
    try:
        entry = board_slot(state, side, target.index)
    except RecommendationStateError as exc:
        raise RecommendationStateError("ability_target_out_of_range") from exc
    if entry.kind != "minion":
        raise RecommendationStateError("target_not_minion")
    entity_id = getattr(entry.entity, "entity_id", None)
    return Target(side, "minion", entry.collection_index, entity_id), entity_id


def _adapt_attack(proposed, state):
    if proposed.source.kind == "hero":
        hero = getattr(state, "my_hero", None)
        if hero is None:
            raise RecommendationStateError("friendly_hero_missing")
        source_target = Target(
            "friendly", "hero", None, getattr(hero, "entity_id", None))
        source_id = getattr(hero, "entity_id", None)
    else:
        source = board_slot(state, "friendly", proposed.source.index)
        if source.kind != "minion":
            raise RecommendationStateError("source_not_minion")
        source_id = getattr(source.entity, "entity_id", None)
        if (proposed.target is None
                and is_starship_card(getattr(source.entity, "card_id", None))):
            # 无攻击目标的星舰操作可以发射尚未启动的星舰。
            manual = LaunchStarshipAction(
                source.collection_index,
                source.entity.card_id,
                source_id,
            )
            return AdaptedAction(
                manual, source_id, None, "starship_launched")
        source_target = Target(
            "friendly", "minion", source.collection_index, source_id)
    if proposed.target is None:
        # A named target must identify exactly one current enemy entity.
        wanted = normalize_card_name(getattr(proposed, "target_name", None))
        matches = []
        if wanted:
            hero = getattr(state, "oppo_hero", None)
            if hero is not None and normalize_card_name(
                    getattr(hero, "name", None)) == wanted:
                matches.append(("hero", hero, None))
            for entry in ordered_board(state, "enemy"):
                if entry.kind == "minion" and normalize_card_name(
                        getattr(entry.entity, "name", None)) == wanted:
                    matches.append(("minion", entry.entity,
                                    entry.collection_index))
        if not matches:
            raise RecommendationStateError("attack_target_required")
        if len(matches) > 1:
            raise RecommendationStateError("attack_target_ambiguous")
        kind, entity, collection_index = matches[0]
        target_id = getattr(entity, "entity_id", None)
        manual_target = Target("enemy", kind, collection_index, target_id)
    elif proposed.target.kind == "hero":
        hero = getattr(state, "oppo_hero", None)
        if hero is None:
            raise RecommendationStateError("enemy_hero_missing")
        target_id = getattr(hero, "entity_id", None)
        manual_target = Target("enemy", "hero", None, target_id)
    else:
        target = board_slot(state, "enemy", proposed.target.index)
        if target.kind != "minion":
            raise RecommendationStateError("target_not_minion")
        target_id = getattr(target.entity, "entity_id", None)
        manual_target = Target("enemy", "minion", target.collection_index,
                               target_id)
    postcondition = ("hero_combat_state_changed"
                     if proposed.source.kind == "hero"
                     else "combat_state_changed")
    return AdaptedAction(AttackAction(source_target, manual_target),
                         source_id, target_id, postcondition)

from hslegend.application.recommendation import AdaptedAction as ApplicationAdaptedAction
from hslegend.application.recommendation_ports import RecommendationAdapterPort


class RecommendationAdapter:
    """Application port implementation over the legacy click-action DTOs."""

    def __init__(self, card_semantics=None):
        self._card_semantics = card_semantics

    def __call__(self, proposed, state):
        """Compatibility callable used by the production RecommendationFlow."""
        adapted = adapt_action(proposed, state)
        # 描述在适配全部完成（含抉择/换牌等 replace 分支）之后再算，保证日志
        # 写的就是最终要点的那个动作；replace 也不会丢掉其它字段。描述只是
        # 日志，生成失败一律退回空串，绝不打断执行。
        try:
            description = describe_adapted(adapted, proposed, state)
        except Exception:
            description = ""
        return replace(adapted, description=description)

    def adapt(self, intent, context):
        proposed = intent
        state = context.details.get("legacy_state") if hasattr(context, "details") else None
        if state is None:
            state = _snapshot_state(context.snapshot)
        adapted = adapt_action(proposed, state)
        manual = adapted.manual_action
        return ApplicationAdaptedAction(
            action_kind=str(getattr(getattr(proposed, "action", "unknown"), "value", getattr(proposed, "action", "unknown"))),
            source_entity_id=adapted.source_entity_id,
            target_entity_id=adapted.target_entity_id,
            postcondition=adapted.postcondition,
            choice_index=getattr(manual, "choice_index", None),
            choice_count=getattr(manual, "choice_count", None),
            choice_name=str(getattr(manual, "choice_name", "") or ""),
            details=(("manual_action", manual),),
        )


__all__ = [name for name in globals() if not name.startswith("_")]
