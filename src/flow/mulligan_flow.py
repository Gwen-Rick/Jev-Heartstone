"""Execute the selected opening hand replacements and confirm."""

from dataclasses import dataclass
from enum import Enum
import time

from ai.card_rules import coin_mana_gain


class MulliganStatus(str, Enum):
    CONFIRMED = "confirmed"
    RETRY = "retry"


class _MulliganChanged(RuntimeError):
    """The game changed while a click was waiting to be sent."""


@dataclass(frozen=True)
class MulliganResult:
    status: MulliganStatus
    selected_zero_based_slots: tuple[int, ...] = ()
    diagnostics: str = ""


# 换牌界面可点击的起手位：手牌数 -> 可替换张数。
# 先手 3 张（3 个位置都能换）；后手 4 张 + 幸运币 = 5 张，幸运币在最右侧、
# 不可替换，所以只有前 4 个位置点得到（与 click.STARTING_CARD_X 坐标表对应）。
CLICKABLE_STARTING_CARDS = {3: 3, 5: 4}


def opening_hand_identity(state):
    hand = tuple((card.card_id, getattr(card, "entity_id", None),
                  getattr(card, "zone_pos", None)) for card in state.my_hand_cards)
    return (getattr(state, "session_id", None), getattr(state, "game_generation", None), hand)


def clickable_starting_count(state):
    hand = state.my_hand_cards
    count = CLICKABLE_STARTING_CARDS.get(len(hand), 0)
    if not count:
        return 0
    coins = [index for index, card in enumerate(hand)
             if getattr(card, "is_coin", False) or coin_mana_gain(card.card_id)]
    if coins != ([count] if count < len(hand) else []):
        return 0
    return count


class MulliganFlow:
    def __init__(self, executor, state_supplier, chooser,
                 action_context=None, stopped=lambda: False,
                 sleep=time.sleep, pre_action_delay=0.0,
                 first_delay=None, retry_delay=None, confirm_ready=None,
                 selection_ready=None):
        self.executor = executor
        self.state_supplier = state_supplier
        self.stopped = stopped
        self.sleep = sleep
        self.first_delay = first_delay if first_delay is not None else pre_action_delay
        self.retry_delay = retry_delay if retry_delay is not None else pre_action_delay
        # 换牌面板“确认”按钮是否就绪的检测回调（None = 不启用前置检测）。
        # 用于“先确认面板在再执行换牌”：按钮不在场就不点击，避免面板未
        # 就绪时盲点。典型实现见 FSM_action.confirm_button_present()。
        self.confirm_ready = confirm_ready
        # choose(state) 返回需要换掉的 0 基手牌下标。
        self.chooser = chooser
        self.selection_ready = selection_ready
        # 换牌是开局固定流程，**不接「活人感」**：提交后不再随机延时/看手牌
        # （用户实测反馈：换牌后对着手牌区乱晃既不像真人也没意义）。对局内的
        # 活人感只由 RecommendationFlow 的 post_action_pause 接管。
        self._delay_done = False
        self._marked_hand = None
        self._marked_slots = set()
        if action_context is None:
            from contextlib import nullcontext
            action_context = nullcontext
        self.action_context = action_context

    def run(self):
        """Validate and submit the zero-based indexes from a strategy chooser."""
        try:
            initial = self.state_supplier()
            fresh = self.state_supplier()
            failure = self._selection_failure(initial, fresh)
            if failure is not None:
                return MulliganResult(MulliganStatus.RETRY, diagnostics=failure)
            clickable_count = clickable_starting_count(fresh)
            if not clickable_count:
                # 起手布局不是 3/5 张时点位的含义未知，不猜（下一轮再看）。
                return MulliganResult(MulliganStatus.RETRY,
                                      diagnostics="mulligan_slot_invalid")
            chosen = tuple(self.chooser(fresh))
            if any(type(index) is not int or not 0 <= index < clickable_count for index in chosen):
                return MulliganResult(MulliganStatus.RETRY, diagnostics="mulligan_slot_invalid")
            selected = tuple(sorted(set(chosen)))
            failure = self._execute_selection(fresh, selected)
            if failure is not None:
                return MulliganResult(MulliganStatus.RETRY,
                                      diagnostics=failure)
            return MulliganResult(MulliganStatus.CONFIRMED, selected)
        except Exception as exc:
            return MulliganResult(
                MulliganStatus.RETRY,
                diagnostics=f"{type(exc).__name__}:{exc}")

    def _selection_failure(self, initial, fresh):
        if self.stopped():
            return "stopped"
        if (getattr(fresh, "is_end", False)
                or getattr(fresh, "game_num_turns_in_play", 0) != 0):
            return "mulligan_stage_changed"
        # Power.log can advance while the same opening hand is still clickable.
        if opening_hand_identity(initial) != opening_hand_identity(fresh):
            return "hand_changed"
        return None

    def _execute_selection(self, initial, selected):
        """Recheck the current hand and confirm button before mouse input."""
        delay = self.retry_delay if self._delay_done else self.first_delay
        if delay > 0:
            print(f"换牌方案已确定（换掉 {len(selected)} 张），"
                  f"等待 {delay:.0f}s 后执行……")
            self.sleep(delay)
        self._delay_done = True
        if self.stopped():
            return "stopped"
        if self.confirm_ready is not None and not self.confirm_ready():
            return "confirm_button_absent"
        fresh = self.state_supplier()
        failure = self._selection_failure(initial, fresh)
        if failure is not None:
            return failure
        if self.selection_ready is not None:
            self.selection_ready(fresh, selected)
        identity = opening_hand_identity(fresh)
        if self._marked_hand != identity:
            self._marked_hand = identity
            self._marked_slots.clear()

        def check_current():
            failure = self._selection_failure(fresh, self.state_supplier())
            if failure is not None:
                raise _MulliganChanged(failure)

        with self.action_context():
            # Replacement clicks toggle marks. A failed confirmation may be
            # retried with the same marks still visible.
            try:
                for index in sorted(self._marked_slots.symmetric_difference(selected)):
                    if self.executor.replace_starting_card(
                        index, len(fresh.my_hand_cards), before_click=check_current,
                    ) is False:
                        raise RuntimeError("换牌点击未送达炉石窗口")
                    self._marked_slots.symmetric_difference_update((index,))
                if self.executor.commit_choose_card(before_click=check_current) is False:
                    raise RuntimeError("换牌确认未送达炉石窗口")
            except _MulliganChanged as exc:
                return str(exc)
            except Exception:
                if not self.stopped():
                    try:
                        self.executor.cancel_click()
                    except Exception:
                        pass
                raise
        return None

    def reset_delay(self):
        """每局换牌开始时调用：首次用 ready_delay，重试用 retry_delay。"""
        self._delay_done = False

    def mark_panel_ready(self):
        """Skip the first delay when the ready animation has already elapsed."""
        self._delay_done = True
