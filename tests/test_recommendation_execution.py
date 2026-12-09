from types import SimpleNamespace
from threading import Event
import unittest
from unittest.mock import Mock, patch

import _srcpath  # noqa: F401
from hslegend.adapters.legacy.recommendation import RecommendationStateError, adapt_action
from hslegend.application.recommendation_flow import (
    FlowStepStatus,
    RecommendationFlow,
    ResultStatus,
)
from hslegend.domain import ActionKind, SlotRef


def minion(entity_id, attacks=0, exhausted=0):
    return SimpleNamespace(entity_id=entity_id, num_attacks_this_turn=attacks,
                           exhausted=exhausted)


def scene(*minions, damage=0):
    return SimpleNamespace(
        is_my_turn=True, game_num_turns_in_play=7, my_last_mana=1,
        my_minions=list(minions), oppo_minions=[], my_locations=[], oppo_locations=[],
        oppo_hero=SimpleNamespace(entity_id="67", damage=damage))


class RecommendationExecutionTests(unittest.TestCase):
    def test_hero_power_uses_logged_entity_and_known_screen_slot(self):
        primary = SimpleNamespace(entity_id="90", card_id="CS2_017", exhausted=0)
        secondary = SimpleNamespace(entity_id="91", card_id="JAIL_446hp", exhausted=0)
        state = scene()
        state.my_hero_powers = [secondary, primary]
        state.my_hero_power = primary
        action = SimpleNamespace(
            action=ActionKind.USE_HERO_POWER, turn_number=7,
            source=SlotRef("hero_power", "friendly", 2), entity_id="90", target=None)

        adapted = adapt_action(action, state)
        self.assertEqual(adapted.manual_action.hero_power_slot, "primary")
        self.assertEqual(adapted.manual_action.hero_power_entity_id, "90")
        action.source = SlotRef("hero_power", "friendly", 1)
        with self.assertRaisesRegex(RecommendationStateError, "hero_power_changed"):
            adapt_action(action, state)

    def test_zero_cost_secondary_power_confirms_from_its_own_exhaustion(self):
        primary = SimpleNamespace(entity_id="90", exhausted=0)
        ready = SimpleNamespace(entity_id="91", exhausted=0)
        used = SimpleNamespace(entity_id="91", exhausted=1)
        before, after = scene(), scene()
        before.my_hero_power = after.my_hero_power = primary
        before.my_hero_powers = [primary, ready]
        after.my_hero_powers = [primary, used]

        check = RecommendationFlow._postcondition
        self.assertTrue(check("hero_power_changed", before, after, "91"))
        self.assertFalse(check("hero_power_changed", before, after, "90"))

    def test_assemble_rejects_a_different_card_in_the_same_slot(self):
        from manual_controller import ManualController

        state = scene()
        state.discover_choice_count = 4
        state.general_choice_visible = True
        state.general_choice_entity_ids = {1: "81"}
        state.general_choice_cards = {1: "ASSEMBLED_PART"}
        action = SimpleNamespace(
            action=ActionKind.ASSEMBLE_CHOICE, turn_number=7,
            source=SlotRef("assemble_slot", "friendly", 2),
            entity_id="81", choice_card_id="ASSEMBLED_PART")

        adapted = adapt_action(action, state)
        self.assertEqual(adapted.manual_action.choice_card_id, "ASSEMBLED_PART")
        self.assertEqual(adapted.postcondition, "discover_panel_resolved")
        state.general_choice_cards[1] = "DIFFERENT_PART"
        with self.assertRaisesRegex(RecommendationStateError, "assemble_choice_changed"):
            adapt_action(action, state)
        executor = Mock()
        controller = ManualController(output_func=lambda _: None, executor=executor)
        self.assertFalse(controller.execute(adapted.manual_action, state).executed)
        executor.choose_assemble_card.assert_not_called()

    def test_logged_timeline_choice_uses_the_hearthstone_timeline_button(self):
        from manual_controller import ManualController

        state = scene()
        state.discover_choice_count = 2
        state.general_choice_visible = True
        state.general_choice_entity_ids = {0: "81", 1: "82"}
        state.general_choice_cards = {0: "TIME_000tb", 1: "TIME_000ta"}
        action = SimpleNamespace(
            action=ActionKind.CHOOSE_DISCOVER, turn_number=7, target=None,
            source=SlotRef("discover_slot", "friendly", 1),
            entity_id="81", choice_card_id="TIME_000tb")
        adapted = adapt_action(action, state)
        executor = Mock()
        controller = ManualController(output_func=lambda _: None, executor=executor)
        self.assertTrue(controller.execute(adapted.manual_action, state).executed)
        executor.choose_timeline.assert_called_once_with("TIME_000tb")
        executor.choose_discover_card.assert_not_called()

    def test_explicit_hand_target_does_not_click_a_minion_in_same_board_slot(self):
        state = scene(SimpleNamespace(entity_id="12", zone_pos=1))
        state.my_hand_cards = [
            SimpleNamespace(entity_id="40", card_id="TARGET", cardtype="MINION"),
            SimpleNamespace(entity_id="41", card_id="SOURCE", cardtype="SPELL"),
        ]
        action = SimpleNamespace(
            action=ActionKind.PLAY_CARD, turn_number=7, card_type="SPELL",
            source=SlotRef("hand_slot", "friendly", 2),
            target=SlotRef("hand_slot", "friendly", 1), target_entity_id="40")
        with patch("hslegend.adapters.legacy.recommendation.is_hand_or_board_target_card",
                   return_value=True):
            adapted = adapt_action(action, state)
        self.assertEqual(adapted.manual_action.target.kind, "hand")
        self.assertEqual(adapted.target_entity_id, "40")

    def test_hero_damage_from_the_wrong_minion_does_not_confirm_attack(self):
        # After a board reflow two same-name minions were in adjacent slots.
        before = scene(minion("39"), minion("72"), damage=16)
        after = scene(minion("39", attacks=1, exhausted=1), minion("72"), damage=19)
        condition = RecommendationFlow._postcondition
        self.assertFalse(condition("combat_state_changed", before, after, "72", "67"))
        self.assertTrue(condition("combat_state_changed", before, after, "39", "67"))

    def test_attack_count_confirms_windfury_before_exhaustion_changes(self):
        before = scene(minion("72"))
        after = scene(minion("72", attacks=1))
        self.assertTrue(RecommendationFlow._postcondition(
            "combat_state_changed", before, after, "72", "67"))

    def test_attack_from_the_right_minion_to_the_wrong_target_is_not_confirmed(self):
        before = scene(minion("72"))
        after = scene(minion("72", attacks=1))
        after.attack_events = {("72", "68"): 1}
        check = RecommendationFlow._postcondition
        self.assertFalse(check("combat_state_changed", before, after, "72", "67"))
        self.assertTrue(check("combat_state_changed", before, after, "72", "68"))

    def test_power_log_records_attack_target_and_ignores_duplicated_task_list(self):
        from log_op import parse_line
        from log_state import LogState, update_state

        line = (
            "D 11:57:32.1446111 GameState.DebugPrintPower() - BLOCK_START BlockType=ATTACK "
            "Entity=[entityName=attacker id=39 zone=PLAY zonePos=1 cardId=JAIL_421 player=2] "
            "EffectCardId=System.Collections.Generic.List`1[System.String] EffectIndex=0 "
            "Target=[entityName=hero id=67 zone=PLAY zonePos=0 cardId=HERO_08g player=1] "
            "SubOption=-1 "
        )
        state = LogState()
        update_state(state, parse_line(line))
        self.assertIsNone(parse_line(line.replace("GameState", "PowerTaskList", 1)))
        self.assertEqual(state.attack_events, {("39", "67"): 1})

    def test_blocked_game_click_raises_inside_managed_action(self):
        import click

        with (patch.object(click, "_to_screen", return_value=(800, 600)),
              patch.object(click, "click_button", return_value=False),
              click.action_cancellation(Event())):
            with self.assertRaisesRegex(RuntimeError, "炉石窗口"):
                click.left_click(800, 600, mapping=object())

    def make_flow(self, state):
        clock = [0.0]
        attack = SimpleNamespace(action=ActionKind.ATTACK,
                                 normalized_instruction="我方2号随从攻击敌方英雄",
                                 turn_number=7, log_revision=22,
                                 source=SlotRef("board_slot", "friendly", 2),
                                 target=SlotRef("hero", "enemy"))
        end_turn = SimpleNamespace(action=ActionKind.END_TURN,
                                   normalized_instruction="结束回合",
                                   turn_number=7, log_revision=22, source=None, target=None)
        identity = ("attack", "72", "67", "")
        planner = Mock()
        planner.plan.side_effect = lambda current, *_args, **_kwargs: (
            [end_turn if identity in current.blocked_action_keys else attack], None)
        planner.take_execution_message.return_value = None
        adapter = Mock(side_effect=lambda proposed, _: SimpleNamespace(
            manual_action=proposed,
            source_entity_id="72" if proposed is attack else None,
            target_entity_id="67" if proposed is attack else None,
            postcondition="combat_state_changed" if proposed is attack else "turn_changed"))
        controller = Mock()
        controller.execute.return_value = SimpleNamespace(
            executed=True, recovery_needed=False, cancelled=False, message="")
        flow = RecommendationFlow(lambda: (state, 22), adapter, controller,
                                  planner, sleep=lambda _: None,
                                  clock=lambda: clock[0], pending_timeout=1,
                                  max_pending_retries=1)
        flow._verify_result = Mock(return_value=ResultStatus.UNCONFIRMED)
        return flow, clock, attack, end_turn

    def test_exhausting_retries_unblocks_the_rest_of_the_turn(self):
        state = scene(minion("39"), minion("72"))
        flow, clock, attack, end_turn = self.make_flow(state)
        flow._run_local_step(state, 22, None)
        clock[0] = 1
        flow._run_local_step(state, 22, None)
        flow._run_local_step(state, 22, None)
        clock[0] = 2
        flow._run_local_step(state, 22, None)
        flow._run_local_step(state, 22, None)
        self.assertEqual([call.args[0] for call in flow.controller.execute.call_args_list],
                         [attack, attack, end_turn])

    def test_alternating_unconfirmed_attacks_keep_their_own_retry_limits(self):
        state = scene(minion("39"), minion("72"))
        flow, clock, attack, end_turn = self.make_flow(state)
        other = SimpleNamespace(**vars(attack))
        other.source = SlotRef("board_slot", "friendly", 1)
        other.normalized_instruction = "我方1号随从攻击敌方英雄"
        base_adapter = flow.adapter.side_effect

        def adapt(proposed, current):
            if proposed is other:
                return SimpleNamespace(manual_action=other, source_entity_id="39",
                                       target_entity_id="67",
                                       postcondition="combat_state_changed")
            return base_adapter(proposed, current)

        def choose(current, *_args, **_kwargs):
            candidates = (attack, other)
            if flow.planner.plan.call_count % 2 == 0:
                candidates = (other, attack)
            for candidate in candidates:
                if flow._action_identity(candidate, adapt(candidate, current)) not in current.blocked_action_keys:
                    return [candidate], None
            return [end_turn], None

        flow.adapter.side_effect = adapt
        flow.planner.plan.side_effect = choose
        flow._run_local_step(state, 22, None)
        for step in range(1, 5):
            clock[0] = step
            flow._run_local_step(state, 22, None)  # Resolve the preceding timeout.
            flow._run_local_step(state, 22, None)  # Let the planner pick again.
        self.assertEqual([call.args[0] for call in flow.controller.execute.call_args_list],
                         [attack, other, attack, other, end_turn])

    def test_consumed_recommendation_is_removed_from_the_next_candidate_list(self):
        state = scene(minion("39"), minion("72"))
        flow, _, attack, end_turn = self.make_flow(state)
        adapted = flow.adapter(attack, state)
        flow.consumed.mark_consumed(flow.consumed.key_for(attack, adapted))
        flow._run_local_step(state, 22, None)
        flow._run_local_step(state, 22, None)
        flow.controller.execute.assert_called_once_with(end_turn, state)

    def test_confirmed_first_attack_can_be_followed_by_a_second(self):
        before = scene(minion("39"), minion("72"))
        flow, _, attack, _ = self.make_flow(before)
        flow._run_local_step(before, 22, None)
        after = scene(minion("39"), minion("72", attacks=1), damage=3)
        attack.log_revision = 23
        flow.state_supplier = lambda: (after, 23)
        flow._run_local_step(after, 23, None)
        self.assertEqual(flow.controller.execute.call_count, 2)

    def test_board_removal_waits_before_trying_the_next_click(self):
        state = scene(minion("39"), minion("72"))
        flow, clock, _, _ = self.make_flow(state)
        flow._run_local_step(state, 22, frozenset({ActionKind.USE_ABILITY}))
        flow.planner.plan.reset_mock()
        state.my_minions.pop(0)
        result = flow._run_local_step(state, 22, None)
        self.assertIs(result.status, FlowStepStatus.OBSERVE)
        self.assertEqual(result.diagnostics, "board_reflow")
        flow.controller.execute.assert_not_called()
        flow.planner.plan.assert_not_called()
        clock[0] = 3
        flow._run_local_step(state, 22, None)
        flow.controller.execute.assert_called_once()

    def test_decision_speech_requires_a_dispatched_action(self):
        state = scene(minion("39"), minion("72"))
        flow, _, attack, _ = self.make_flow(state)
        message = "[SYS] DeepSeek #23 我方2号随从攻击敌方英雄"
        flow.planner.take_execution_message.return_value = message
        flow.controller.execute.return_value.executed = False
        flow.controller.execute.return_value.recovery_needed = True
        flow._run_local_step(state, 22, None)
        flow.planner.take_execution_message.assert_not_called()
        flow._clear_pending()
        flow.consumed.discard(flow.consumed.key_for(attack, flow.adapter(attack, state)))
        flow.controller.execute.return_value.executed = True
        flow._run_local_step(state, 22, None)
        flow.planner.take_execution_message.assert_called_once_with(attack)
        flow.controller.output.assert_any_call(message)
