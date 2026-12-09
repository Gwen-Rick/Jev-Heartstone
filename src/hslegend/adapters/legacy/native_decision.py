"""Translate the DeepSeek planner's structured action for the native CLI."""

from hslegend.application.dto import RecommendationMode, RecommendationObservation
from hslegend.application.runtime import OperationCancelled
from hslegend.domain import ActionKind

from .deepseek_planner import DecisionUnavailable, mulligan_instruction


_CARD_LABELS = {"MINION": "随从", "SPELL": "法术", "WEAPON": "武器",
                "LOCATION": "地标", "HERO": "英雄"}


def _instruction(action):
    if action.choice_name or action.choice_card_id:
        raise RuntimeError("native_choice_action_unsupported")
    kind = action.action
    if kind == ActionKind.END_TURN:
        return "结束回合"
    if kind == ActionKind.PLAY_CARD and action.card_type in _CARD_LABELS:
        lines = [f"打出{action.source.index}号位{_CARD_LABELS[action.card_type]}"]
    elif kind == ActionKind.ATTACK:
        lines = ["操作我方英雄攻击" if action.source.kind == "hero"
                 else f"操作{action.source.index}号位随从攻击"]
    elif kind == ActionKind.USE_HERO_POWER:
        lines = ["使用英雄技能"]
    elif kind == ActionKind.USE_LOCATION:
        lines = [f"操作{action.source.index}号位地标"]
    else:
        raise RuntimeError("native_turn_action_unsupported")
    if action.destination is not None:
        lines.append(f"放置于我方{action.destination.index}号位")
    if action.target is not None:
        side = {"friendly": "我方", "enemy": "对方"}[action.target.owner]
        if action.target.kind == "hero":
            target = "英雄"
        elif action.target.kind in ("minion", "board_slot"):
            target = f"{action.target.index}号位随从"
        else:
            raise RuntimeError("native_target_unsupported")
        lines.append(f"目标是{side}{target}")
    return "\n".join(lines)


class NativeDecisionSource:
    def __init__(self, current_log_state, strategy_state, planner, choose_mulligan, stopped):
        self._current_log_state = current_log_state
        self._strategy_state = strategy_state
        self._planner = planner
        self._choose_mulligan = choose_mulligan
        self._stopped = stopped

    def recommend(self, snapshot, mode):
        raw = self._current_log_state()
        if (raw.revision != snapshot.log_revision or raw.game_generation != snapshot.game_generation
                or raw.game_num_turns_in_play != snapshot.turn_number):
            raise DecisionUnavailable("stale_power_log_snapshot")
        state = self._strategy_state(raw)
        state.log_revision = snapshot.log_revision
        if mode == RecommendationMode.MULLIGAN:
            if self._stopped():
                raise OperationCancelled("stopped")
            selected = tuple(sorted(set(self._choose_mulligan(state))))
            if self._stopped():
                raise OperationCancelled("stopped")
            instruction = mulligan_instruction(selected)
        elif mode == RecommendationMode.TURN:
            if getattr(state, "discover_choice_count", None) is not None:
                raise RuntimeError("native_choice_action_unsupported")
            actions, _ = self._planner.plan(state, state.my_last_mana, stopped=self._stopped)
            if self._stopped():
                raise OperationCancelled("stopped")
            if not actions:
                raise DecisionUnavailable("no_current_action")
            instruction = _instruction(actions[0])
        else:
            raise ValueError("invalid recommendation mode")
        return RecommendationObservation(mode, instruction, 1.0,
                                         f"local:{mode.value}:{snapshot.snapshot_id}", snapshot.snapshot_id)
