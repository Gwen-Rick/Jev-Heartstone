"""Execute exactly one validated recommendation and verify its result."""

from dataclasses import dataclass
from enum import Enum
import inspect
import time

from hslegend.application.hand_animation import HandAnimationDelay
from hslegend.domain import ActionKind
from hslegend.application.consumed_actions import (
    ConsumedActionStore,
    choice_option_identity,
    consumed_key,
)


# 「回合号还没记录过」的哨兵：不能用 None，因为有些状态里回合号就是 None。
_UNSET_TURN = object()

# The game log can compact entity slots before the on-screen death animation.
_BOARD_REFLOW_SECONDS = 2.5

# 重试前刷新的等待上限（秒）：日志/状态类重试先等日志 revision 前进，避免拿
# 上一步的旧场面重算动作（用户 2026-10-31：「重试前要刷新各个信息再重试」）。
RETRY_REFRESH_TIMEOUT = 1.5

# 刷新轮询间隔（秒）：每次睡这么久再问一次状态，直到 revision 前进或超时。
_RETRY_REFRESH_INTERVAL = 0.2

# 日志状态失效时，重试前先等待最新的日志 revision。
_RETRY_REFRESH_CODES = frozenset({
    "revision_changed",
    "duplicate_board_position",
    "turn_changed",
})


def _accepts_action_kind(hook) -> bool:
    """挂点是否接受 action_kind 参数（老挂点只接受 0 个参数）。

    按函数签名判断，而不是靠 TypeError 兜底——挂点内部真正的 TypeError 会被
    误当成“参数不对”，反而把错误吞掉。
    """
    try:
        parameters = inspect.signature(hook).parameters
    except (TypeError, ValueError):
        return False
    for parameter in parameters.values():
        if parameter.kind in (inspect.Parameter.POSITIONAL_ONLY,
                              inspect.Parameter.POSITIONAL_OR_KEYWORD,
                              inspect.Parameter.VAR_POSITIONAL):
            return True
    return False


class FlowStepStatus(str, Enum):
    EXECUTED = "executed"
    OBSERVE = "observe"
    RETRY = "retry"


class ResultStatus(str, Enum):
    CONFIRMATION_PENDING = "confirmation_pending"
    UNCONFIRMED = "unconfirmed"


@dataclass(frozen=True)
class FlowStepResult:
    status: FlowStepStatus
    diagnostics: str = ""


@dataclass
class PendingRecommendationAction:
    """A dispatched action whose result cannot yet be confirmed safely."""

    instruction: str
    turn_number: int
    action_kind: ActionKind
    source_entity_id: str | None
    target_entity_id: str | None
    postcondition: str
    before_state: object
    before_revision: int
    # 同一个待确认动作已重试的次数。
    attempts: int = 0
    # 到这个时刻（monotonic）仍未确认，就认为这次点击被客户端丢掉了。
    deadline: float = 0.0
    # 点的是哪张选项面板的哪个选项（见 consumed_actions.choice_option_identity）：
    # 拼 pending 的消费 key 时要跟 key_for 用同一份身份，否则解不掉消费标记。
    choice_option_identity: tuple[object, ...] | None = None
    action_identity: tuple[object, ...] | None = None


class RecommendationFlow:
    def __init__(self, state_supplier, adapter, controller, planner,
                 sleep=time.sleep, clock=time.monotonic,
                 stopped=lambda: False, consumed=None, post_action_delay=0.0,
                 post_action_pause=None, hand_animation_delay=None,
                 draw_extra_delay_per_card=0.0, pending_timeout=3.0,
                 max_pending_retries=2):
        self.state_supplier = state_supplier
        self.adapter = adapter
        self.controller = controller
        self.planner = planner
        self.sleep = sleep
        self.clock = clock
        self.stopped = stopped
        self.consumed = consumed or ConsumedActionStore()
        self.post_action_delay = post_action_delay
        # 挂点接管本次等待时，跳过固定的操作后延时。
        self.post_action_pause = post_action_pause
        # 挂点是否接受 action_kind（新挂点会据此决定“看手牌”还是“看场面”）。
        self._pause_takes_action_kind = (
            post_action_pause is not None
            and _accepts_action_kind(post_action_pause))
        # 「抽牌额外延时」（秒/张，网页「延时设置」可调）。判定看手牌入场数：
        #   * 每回合开始那一下的常规抽 1 张不算（那 1 张是免费的）；
        #   * 同一回合里再多抽的（比如开局一次抽 2 张）要算；
        #   * 回合内任何操作触发的抽牌，每张都算。
        self.draw_extra_delay_per_card = float(draw_extra_delay_per_card or 0.0)
        # 客户端可能在动画期间丢弃点击。超过等待上限后重新规划并尝试。
        self.pending_timeout = max(0.0, float(pending_timeout or 0.0))
        self.max_pending_retries = max(0, int(max_pending_retries or 0))
        self._seen_entry_count = None
        # 免费那张只让给“我方这个回合还没执行过动作时”出现的第一次手牌增加，
        # 这样 Power.log 晚几拍、出牌抽到的牌先被看到时，也不会被误当成免费那张。
        self._entry_turn = _UNSET_TURN
        self._entry_turn_exempt_used = False
        self._acted_this_turn = False
        self.hand_animation_delay = (
            hand_animation_delay
            if hand_animation_delay is not None
            else HandAnimationDelay(clock=clock))
        self.pending_action = None
        self._last_revision = None
        # 本回合同一动作的失败计数和跳过记录。
        self._failed_local_actions = {}
        self._blocked_local_actions = set()
        self._local_turn = _UNSET_TURN
        self._board_entities = None
        self._board_ready_at = 0.0
        # 预备过的实体（本回合不能重复预备/交易）。
        self._prepared_entity_ids = set()
        # 单个动作的重试计数在 pending 清空后继续保留。
        self._local_retry_counts = {}

    def _retry(self, code):
        if code in _RETRY_REFRESH_CODES:
            self._refresh_before_retry(self._last_revision, timeout=0.8)
        return FlowStepResult(FlowStepStatus.RETRY, code)

    def _refresh_before_retry(self, min_revision, timeout=None, announce=True):
        """重试前先刷新日志状态，最多等 ``timeout`` 秒让 revision 前进。

        先取一次 ``(state, revision)``；revision 还没超过 ``min_revision`` 时
        sleep ``_RETRY_REFRESH_INTERVAL`` 再取，直到 revision 前进 / 等待超过
        上限 / ``stopped()``；返回最新的 ``(state, revision)``。真的等待过才打
        一行诊断（A→B + 等待时长），让日志能区分“刷新过”和“还在用旧信息”。

        等待时长按实际 sleep 累加，不依赖注入的 clock：测试里冻结的假时钟也
        不会让这里空转。

        ``announce=False`` 时不打 ``[SYS] 重试前刷新`` 诊断行：执行后的证据
        窗口也走这里等日志落地，那种“等待”不是重试，打出来会被当成异常。
        """
        limit = (RETRY_REFRESH_TIMEOUT if timeout is None
                 else max(0.0, float(timeout)))
        state, revision = self.state_supplier()
        waited = 0.0
        advanced_from = revision if min_revision is None else min_revision
        while (revision <= advanced_from and waited < limit
               and not self.stopped()):
            self.sleep(_RETRY_REFRESH_INTERVAL)
            waited += _RETRY_REFRESH_INTERVAL
            state, revision = self.state_supplier()
        if waited > 0 and announce:
            self._announce(
                f"[SYS] 重试前刷新：日志 revision {advanced_from}→{revision}"
                f"（等待 {waited:.1f}s）")
        return state, revision

    def run_player_turn_step(self, allowed_action_kinds=None):
        """用最新对局状态向 DeepSeek 取下一步，校验后执行。"""
        try:
            if self.stopped():
                return FlowStepResult(FlowStepStatus.OBSERVE, "stopped")
            state, revision = self.state_supplier()
            self._last_revision = revision
            self.hand_animation_delay.observe(
                getattr(state, "hand_entry_count", 0))
            # 回合开始的常规抽 1 张不算；这里处理“抽了 2 张以上”和上一步动作
            # 触发、日志晚几拍才写出来的抽牌。
            self._account_hand_entries(state)
            if not state.is_my_turn:
                self._clear_pending()
                return FlowStepResult(FlowStepStatus.OBSERVE, "opponent_turn")
            if (self.pending_action is not None
                    and self.pending_action.turn_number
                    != state.game_num_turns_in_play):
                self._clear_pending()
            return self._run_local_step(state, revision, allowed_action_kinds)
        except Exception as exc:
            return self._retry(f"{type(exc).__name__}:{exc}")

    def _run_local_step(self, state, revision, allowed_action_kinds):
        planner = self.planner
        turn = state.game_num_turns_in_play
        if self._local_turn is _UNSET_TURN or turn != self._local_turn:
            self._local_turn = turn
            self._failed_local_actions.clear()
            self._blocked_local_actions.clear()
            self._prepared_entity_ids.clear()
            self._local_retry_counts.clear()
            self._board_entities = None
            self._board_ready_at = 0.0
        self._observe_board_removals(state)
        # 动作未确认时，等 Power.log 更新或到达重试时间。
        pending = self.pending_action
        if pending is not None:
            confirmed = (
                revision > pending.before_revision
                and self._postcondition(
                    pending.postcondition, pending.before_state, state,
                    pending.source_entity_id, pending.target_entity_id)
            )
            if confirmed:
                if pending.action_kind in (
                        ActionKind.ATTACK, ActionKind.USE_ABILITY,
                        ActionKind.USE_MINION_ABILITY, ActionKind.USE_HERO_POWER):
                    # A confirmed use must not suppress another use once the
                    # planner sees it available on the current board.
                    self.consumed.discard(self._pending_consumed_key(pending))
                self._local_retry_counts.pop(pending.action_identity, None)
                self._clear_pending()
            elif (self.pending_timeout > 0
                    and self.clock() >= pending.deadline):
                self.consumed.discard(self._pending_consumed_key(pending))
                self._clear_pending()
                if pending.attempts < self.max_pending_retries:
                    count = pending.attempts + 1
                    self._local_retry_counts[pending.action_identity] = count
                    self._announce(
                        f"[SYS] 动作 {self.pending_timeout:.0f}s 未确认，"
                        f"重新执行（第 {count} 次）")
                else:
                    if (pending.action_identity is not None
                            and pending.action_kind is not ActionKind.END_TURN):
                        self._blocked_local_actions.add(pending.action_identity)
                    self._local_retry_counts.pop(pending.action_identity, None)
                    self._announce("[SYS] 动作重试仍未确认，重新评估当前回合。")
                return FlowStepResult(
                    FlowStepStatus.OBSERVE, "awaiting_action_confirmation")
            else:
                return FlowStepResult(
                    FlowStepStatus.OBSERVE, "awaiting_action_confirmation")
        if allowed_action_kinds is None and self.clock() < self._board_ready_at:
            return FlowStepResult(FlowStepStatus.OBSERVE, "board_reflow")
        # 向 DeepSeek 提供本回合失败的动作和已经预备的手牌。
        try:
            state.blocked_action_keys = set(self._blocked_local_actions)
            state.prepared_entity_ids = set(self._prepared_entity_ids)
            state.acted_this_turn = self._acted_this_turn
        except Exception:
            pass
        try:
            plan = planner.plan
            if allowed_action_kinds is not None:
                plan = getattr(planner, "plan_for_modal", plan)
            actions, _ = plan(
                state, getattr(state, "my_last_mana", 0),
                stopped=self.stopped)
        except Exception as exc:
            self._announce(
                f"[SYS] DeepSeek 决策失败：{type(exc).__name__}: {exc}")
            return self._retry("deepseek_failed")
        if not actions:
            return self._retry("no_deepseek_action")
        chosen = actions[0]
        print(f"[推荐] {chosen.normalized_instruction}")
        if (allowed_action_kinds is not None
                and chosen.action not in allowed_action_kinds):
            return FlowStepResult(FlowStepStatus.OBSERVE, "turn_not_ready")
        if chosen.action == ActionKind.MULLIGAN:
            return FlowStepResult(
                FlowStepStatus.OBSERVE, "stale_mulligan_recommendation")
        fresh_state, fresh_revision = self._wait_for_hand_animation()
        if self.stopped():
            return FlowStepResult(FlowStepStatus.OBSERVE, "stopped")
        if chosen.turn_number != fresh_state.game_num_turns_in_play:
            return self._retry("turn_changed")
        self._observe_board_removals(fresh_state)
        if revision != fresh_revision or chosen.log_revision != revision:
            return self._retry("revision_changed")
        if allowed_action_kinds is None and self.clock() < self._board_ready_at:
            return FlowStepResult(FlowStepStatus.OBSERVE, "board_reflow")
        if (not getattr(fresh_state, "is_my_turn", False)
                and getattr(fresh_state, "discover_choice_count", None)
                not in (1, 2, 3, 4)):
            return FlowStepResult(FlowStepStatus.OBSERVE, "opponent_turn")
        adapted = self.adapter(chosen, fresh_state)
        identity = self._action_identity(chosen, adapted)
        key = self.consumed.key_for(chosen, adapted)
        if self.consumed.contains(key):
            self._blocked_local_actions.add(identity)
            return FlowStepResult(FlowStepStatus.OBSERVE, "already_consumed")
        next_attempts = self._local_retry_counts.get(identity, 0)
        print(f"[执行] {self._execution_text(adapted, chosen)}")
        result = self.controller.execute(adapted.manual_action, fresh_state)
        if getattr(result, "cancelled", False):
            return FlowStepResult(FlowStepStatus.OBSERVE, "stopped")
        if not result.executed and not result.recovery_needed:
            self._record_local_failure(chosen, adapted)
            return self._retry("execution_failed")
        execution_message = getattr(planner, "take_execution_message", None)
        if result.executed and callable(execution_message):
            decision = execution_message(chosen)
            if isinstance(decision, str):
                self._announce(decision)
        self._print_execution_result(result)
        self.consumed.mark_consumed(key)
        self._acted_this_turn = True
        if (chosen.action == ActionKind.TRADE_CARD
                and chosen.normalized_instruction.startswith("预备")
                and adapted.source_entity_id is not None):
            self._remember_prepared_card(chosen, adapted, fresh_state)
        paused = False
        if self.post_action_pause is not None:
            try:
                if self._pause_takes_action_kind:
                    paused = bool(self.post_action_pause(chosen.action))
                else:
                    paused = bool(self.post_action_pause())
            except Exception:
                paused = False
        if not paused and self.post_action_delay:
            output = getattr(self.controller, "output", None)
            if output is not None:
                try:
                    output(
                        f"[SYS] 操作结束，延时 "
                        f"{self.post_action_delay:.1f}s 后继续")
                except Exception:
                    pass
            self.sleep(self.post_action_delay)
        if self.stopped():
            return FlowStepResult(FlowStepStatus.OBSERVE, "stopped")
        if self.draw_extra_delay_per_card > 0:
            self._account_hand_entries(self.state_supplier()[0])
        verified = self._verify_result(
            chosen, adapted, fresh_state, fresh_revision)
        self._set_pending(chosen, adapted, fresh_state, fresh_revision,
                          attempts=next_attempts)
        return FlowStepResult(
            FlowStepStatus.OBSERVE,
            "waiting_recommendation_update"
            if verified == ResultStatus.CONFIRMATION_PENDING
            else "awaiting_action_confirmation")

    @staticmethod
    def _slot_identity(slot):
        if slot is None:
            return ""
        return f"{slot.kind}:{slot.owner or ''}:{slot.index or ''}"

    def _action_identity(self, proposed, adapted):
        """同一动作的去重键：动作类型 + 实体（或位置）+ 目标。"""
        source_entity_id = (
            (getattr(adapted, "source_entity_id", None)
             if adapted is not None else None)
            or getattr(proposed, "entity_id", None))
        target_entity_id = (
            (getattr(adapted, "target_entity_id", None)
             if adapted is not None else None)
            or getattr(proposed, "target_entity_id", None))
        source_key = (str(source_entity_id) if source_entity_id
                      else self._slot_identity(proposed.source))
        target_key = (str(target_entity_id) if target_entity_id
                      else self._slot_identity(proposed.target))
        return (proposed.action.value, source_key, target_key,
                getattr(proposed, "choice_card_id", None) or "")

    def _record_local_failure(self, proposed, adapted):
        """同一动作连续失败 6 次后本回合跳过（等动画播完再重试的兜底）。"""
        identity = self._action_identity(proposed, adapted)
        attempts = self._failed_local_actions.get(identity, 0) + 1
        self._failed_local_actions[identity] = attempts
        if attempts >= 6 and identity not in self._blocked_local_actions:
            self._blocked_local_actions.add(identity)
            print(f"[兜底] 相同动作连续失败 {attempts} 次，本回合跳过："
                  f"{proposed.normalized_instruction}")
        return attempts

    def _observe_board_removals(self, state):
        entities = {
            (zone, entity.entity_id)
            for zone in ("my_minions", "oppo_minions", "my_locations", "oppo_locations")
            for entity in (getattr(state, zone, ()) or ())
            if getattr(entity, "entity_id", None) is not None
        }
        if self._board_entities is not None and self._board_entities - entities:
            self._board_ready_at = self.clock() + _BOARD_REFLOW_SECONDS
        self._board_entities = entities

    def _remember_prepared_card(self, proposed, adapted, before_state):
        """记住预备后的手牌实体（Power.log 可能换新 entity id）。"""
        source_id = str(adapted.source_entity_id)
        before_card = next(
            (card for card in before_state.my_hand_cards
             if str(getattr(card, "entity_id", "")) == source_id), None)
        if before_card is None:
            self._prepared_entity_ids.add(source_id)
            return
        try:
            expected_cost = max(
                0, int(before_card.current_cost)
                - int(before_state.my_last_mana) - 1)
        except (TypeError, ValueError, AttributeError):
            expected_cost = None
        after_state, _ = self.state_supplier()
        after_cards = list(getattr(after_state, "my_hand_cards", ()) or ())
        if any(str(getattr(card, "entity_id", "")) == source_id
               for card in after_cards):
            self._prepared_entity_ids.add(source_id)
            return
        old_ids = {str(getattr(card, "entity_id", ""))
                   for card in before_state.my_hand_cards}
        candidates = [
            card for card in after_cards
            if getattr(card, "card_id", None)
            == getattr(before_card, "card_id", None)
            and str(getattr(card, "entity_id", "")) not in old_ids
            and (expected_cost is None
                 or getattr(card, "current_cost", None) == expected_cost)
        ]
        if len(candidates) == 1:
            self._prepared_entity_ids.add(
                str(getattr(candidates[0], "entity_id", "")))
        else:
            self._prepared_entity_ids.add(source_id)

    def _wait_for_hand_animation(self):
        """等待手牌入场动画完成，再取最新状态做校验（上游性能调优逻辑）。"""
        stopped = getattr(self, "stopped", lambda: False)
        while True:
            if stopped():
                state, revision = self.state_supplier()
                return state, revision
            state, revision = self.state_supplier()
            self.hand_animation_delay.observe(
                getattr(state, "hand_entry_count", 0))
            remaining = self.hand_animation_delay.remaining()
            if remaining <= 0:
                return state, revision
            self.sleep(remaining)
            if stopped():
                state, revision = self.state_supplier()
                return state, revision

    # -------------------------------------------------- 抽牌额外延时（回合内抽牌）
    @staticmethod
    def _hand_entry_count(state):
        """手牌入场计数（Power.log 里 ZONE→HAND 的累计次数）。"""
        try:
            return int(getattr(state, "hand_entry_count", 0) or 0)
        except (TypeError, ValueError):
            return 0

    def _account_hand_entries(self, state):
        """我方回合手牌变多 = 抽到牌 → 每张追加「抽牌额外延时」。

        规则（按需求）：
          * 每回合开始那一下的常规抽 1 张不算（本回合我方还没动作过时让掉 1 张）；
          * 同一回合里再多抽的（开局一次抽 2 张）算；
          * 回合内任何操作触发的抽牌，每张都算。
        对手回合的抽牌不归我们延时；换局导致计数清零时重新开始记账。
        该功能关闭（0 秒/张）时直接不记账。
        """
        if self.draw_extra_delay_per_card <= 0:
            return 0
        count = self._hand_entry_count(state)
        previous = self._seen_entry_count
        self._seen_entry_count = count

        turn = getattr(state, "game_num_turns_in_play", None)
        if self._entry_turn is _UNSET_TURN or turn != self._entry_turn:
            # 新回合（或新的一局）：免费那张与“本回合动作记录”都重新开始。
            self._entry_turn = turn
            self._entry_turn_exempt_used = False
            self._acted_this_turn = False

        if previous is None or count == previous:
            return 0
        if count < previous:                     # 换局/计数清零
            return 0
        if not getattr(state, "is_my_turn", False):
            return 0

        gained = count - previous
        if not self._entry_turn_exempt_used and not self._acted_this_turn:
            # 我方本回合还没动作过 → 这次增加是回合开始的常规抽牌，让掉 1 张。
            self._entry_turn_exempt_used = True
            gained -= 1
        if gained <= 0:
            return 0
        extra = gained * self.draw_extra_delay_per_card
        if extra <= 0:
            return gained
        self._announce(f"[SYS] 抽到 {gained} 张牌，额外延时 {extra:.1f}s 后继续")
        self.sleep(extra)
        return gained

    def _announce(self, text):
        """把延时说明打到控制台与浮窗（浮窗按「延时」关键字收）。

        只走**一个**通道：ManualController.output 默认就是 print，而 web_ui 用
        _TeeStream 把 stdout 转进 _log → log_overlay.push。原来 print + output
        各推一次，同一行会在浮窗里出现两条完全一样的日志（抽牌额外延时实测）。
        """
        output = getattr(self.controller, "output", None)
        if output is not None:
            try:
                output(text)
            except Exception:
                pass
            return
        try:
            print(text)
        except Exception:
            pass

    @staticmethod
    def _execution_text(adapted, proposed):
        """执行日志里“执行了什么”：适配描述优先，缺失时退回推荐原文。

        应用层不 import 适配层（分层约束），只 getattr 读纯数据字段；旧测试
        注入的动作对象没有 description 时同样走兜底。
        """
        description = str(getattr(adapted, "description", "") or "")
        return description or str(
            getattr(proposed, "normalized_instruction", "") or "")

    @staticmethod
    def _print_execution_result(result):
        """点击成功后补一行执行结果（``message`` 为空则不打印）。"""
        if not getattr(result, "executed", False):
            return
        message = str(getattr(result, "message", "") or "")
        if message:
            print(f"[SYS] 执行结果：{message}")

    def _verify_result(self, proposed, adapted, before_state, before_revision):
        """留出 Power.log 的写入时间，再区分已看到变化与暂未确认。"""
        after_state, after_revision = self.state_supplier()
        log_changed = (after_revision > before_revision
                       and self._postcondition(
                           adapted.postcondition, before_state, after_state,
                           adapted.source_entity_id,
                           adapted.target_entity_id))
        if not log_changed:
            # 点击后 Power.log 常晚 0.5~2s 才落盘：先等一小段证据再判“未确认”。
            # 以前立刻判 UNCONFIRMED 会把它当成“点丢了”，3s 后重击同一条推荐
            # （2026-11-13 长跑 145 次、占执行 22%，每次多花约 5.6s，还存在
            # 重复点击/误操作风险）。复用 _retry 里同样的 0.8s，不新增延时参数。
            after_state, after_revision = self._refresh_before_retry(
                before_revision, timeout=0.8, announce=False)
            log_changed = (after_revision > before_revision
                           and self._postcondition(
                               adapted.postcondition, before_state, after_state,
                               adapted.source_entity_id,
                               adapted.target_entity_id))
        if log_changed or proposed.action in (
                ActionKind.CHOOSE_DISCOVER, ActionKind.SELECT_TARGET):
            return ResultStatus.CONFIRMATION_PENDING
        return ResultStatus.UNCONFIRMED

    @staticmethod
    def _pending_consumed_key(pending) -> tuple:
        """与 ConsumedActionStore.key_for 同构，用来在重试前解除消费标记。"""
        return consumed_key(
            pending.turn_number,
            pending.instruction,
            pending.source_entity_id,
            pending.target_entity_id,
            pending.postcondition,
            pending.choice_option_identity,
        )

    def _set_pending(self, proposed, adapted, before_state, before_revision,
                     attempts=0):
        self.pending_action = PendingRecommendationAction(
            instruction=proposed.normalized_instruction,
            turn_number=proposed.turn_number,
            action_kind=proposed.action,
            source_entity_id=adapted.source_entity_id,
            target_entity_id=adapted.target_entity_id,
            postcondition=adapted.postcondition,
            before_state=before_state,
            before_revision=before_revision,
            attempts=attempts,
            deadline=self.clock() + self.pending_timeout,
            choice_option_identity=choice_option_identity(adapted),
            action_identity=self._action_identity(proposed, adapted),
        )

    def _clear_pending(self):
        self.pending_action = None

    @staticmethod
    def _postcondition(kind, before, after, source_entity_id=None,
                       target_entity_id=None):
        if kind == "turn_changed":
            return (after.game_num_turns_in_play != before.game_num_turns_in_play
                    or not after.is_my_turn)
        if kind == "hand_card_left":
            return source_entity_id not in {
                getattr(card, "entity_id", None)
                for card in after.my_hand_cards}
        if kind == "tempt_mana_spent":
            # 预备：卡牌拖进牌库后马上回到手牌（实体可能换新 id），判定依据是
            # 剩余法力被消耗（预备消耗全部剩余法力）或手牌内容发生变化。
            if after.my_last_mana != before.my_last_mana:
                return True
            before_ids = {getattr(card, "entity_id", None)
                          for card in before.my_hand_cards}
            after_ids = {getattr(card, "entity_id", None)
                         for card in after.my_hand_cards}
            return before_ids != after_ids
        if kind == "hero_power_changed":
            old_power = RecommendationFlow._hero_power_entity(before, source_entity_id)
            new_power = RecommendationFlow._hero_power_entity(after, source_entity_id)
            return (getattr(new_power, "exhausted", 0)
                    != getattr(old_power, "exhausted", 0)
                    or after.my_last_mana != before.my_last_mana)
        if kind in ("choice_resolved", "discover_panel_resolved"):
            before_choice = getattr(before, "general_choice_id", None)
            panel_changed = (before_choice is not None
                             and before_choice != getattr(after, "general_choice_id", None))
            if kind == "discover_panel_resolved":
                return panel_changed
            if panel_changed:
                return True
            if (getattr(before, "discover_choice_count", None) in (1, 2, 3, 4)
                    and getattr(after, "discover_choice_count", None) is None):
                return True
            before_hand = tuple(
                getattr(card, "entity_id", None)
                for card in before.my_hand_cards)
            after_hand = tuple(
                getattr(card, "entity_id", None)
                for card in after.my_hand_cards)
            return before_hand != after_hand
        if kind == "location_changed":
            old = RecommendationFlow._entity_by_id(
                before.my_locations, source_entity_id)
            new = RecommendationFlow._entity_by_id(
                after.my_locations, source_entity_id)
            return new is None or (
                getattr(new, "action_cooldown", 0)
                != getattr(old, "action_cooldown", 0)
                or getattr(new, "damage", 0) != getattr(old, "damage", 0))
        if kind == "starship_launched":
            old = RecommendationFlow._entity_by_id(
                before.my_minions, source_entity_id)
            new = RecommendationFlow._entity_by_id(
                after.my_minions, source_entity_id)
            return old is not None and (
                new is None
                or getattr(new, "card_id", None)
                != getattr(old, "card_id", None))
        if kind == "ability_used":
            # 古神技能四个效果都一定看得见：扣蓝（领域/仆从要 2 费）、召唤
            # 随从、加 Buff、造成伤害/吸血。任一变化即算"技能真的结算了"。
            if (getattr(after, "my_last_mana", None)
                    != getattr(before, "my_last_mana", None)):
                return True
            for attr in ("my_minions", "oppo_minions"):
                if (RecommendationFlow._minion_stats(before, attr)
                        != RecommendationFlow._minion_stats(after, attr)):
                    return True
            return (getattr(getattr(after, "my_hero", None), "health", None)
                    != getattr(getattr(before, "my_hero", None), "health",
                               None))
        if kind in ("combat_state_changed", "hero_combat_state_changed"):
            observed = RecommendationFlow._attack_event_result(
                before, after, source_entity_id, target_entity_id)
            if observed is not None:
                return observed
            if kind == "hero_combat_state_changed":
                return RecommendationFlow._attacker_changed(
                    getattr(before, "my_hero", None), getattr(after, "my_hero", None))
            old_source = RecommendationFlow._entity_by_id(
                before.my_minions, source_entity_id)
            new_source = RecommendationFlow._entity_by_id(
                after.my_minions, source_entity_id)
            return RecommendationFlow._attacker_changed(old_source, new_source)
        return False

    @staticmethod
    def _hero_power_entity(state, entity_id):
        fallback = getattr(state, "my_hero_power", None)
        if entity_id is None:
            return fallback
        powers = getattr(state, "my_hero_powers", None) or (fallback,)
        return RecommendationFlow._entity_by_id(powers, entity_id)

    @staticmethod
    def _attack_event_result(before, after, source_entity_id, target_entity_id):
        if source_entity_id is None or target_entity_id is None:
            return None
        source, target = str(source_entity_id), str(target_entity_id)
        old = getattr(before, "attack_events", {})
        new = getattr(after, "attack_events", {})
        if new.get((source, target), 0) > old.get((source, target), 0):
            return True
        if any(actor == source and count > old.get((actor, victim), 0)
               for (actor, victim), count in new.items()):
            return False
        return None

    @staticmethod
    def _attacker_changed(before, after):
        if before is None:
            return False
        if after is None:
            return True
        return (getattr(after, "num_attacks_this_turn", 0)
                > getattr(before, "num_attacks_this_turn", 0)
                or (getattr(before, "exhausted", 0) == 0
                    and getattr(after, "exhausted", 0) > 0))

    @staticmethod
    def _minion_stats(state, attr):
        """场上随从的 {实体 id: (伤害, 血量)}，用来判断技能有没有改场面。"""
        return {
            getattr(entity, "entity_id", None): (
                getattr(entity, "damage", None),
                getattr(entity, "health", None))
            for entity in (getattr(state, attr, ()) or ())
        }

    @staticmethod
    def _entity_by_id(collection, entity_id):
        return next((entity for entity in collection
                     if getattr(entity, "entity_id", None) == entity_id), None)
