from contextlib import nullcontext
import json
from types import SimpleNamespace
import unittest
from unittest.mock import ANY, Mock, call, patch

import _srcpath  # noqa: F401
from hslegend.adapters.legacy import deepseek_planner
from src.flow.mulligan_flow import MulliganFlow


def opening_hand(*, coin=False, **values):
    ids = ["EX1_001", "EX1_002", "EX1_004"]
    if coin:
        ids += ["EX1_005", "GAME_005"]
    hand = [SimpleNamespace(card_id=card_id, entity_id=str(30 + index), zone_pos=index,
                            current_cost=index + 1, is_coin=card_id == "GAME_005")
            for index, card_id in enumerate(ids, 1)]
    return SimpleNamespace(**(dict(
        my_hand_cards=hand, game_generation=8, session_id="PRIVATE_SESSION",
        my_name="PRIVATE_PLAYER", is_end=False, game_num_turns_in_play=0,
        log_revision=72,
    ) | values))


class DeepSeekMulliganTests(unittest.TestCase):
    def test_second_player_chooses_from_all_subsets_without_the_coin(self):
        choose = Mock(return_value=9)
        planner = deepseek_planner.DeepSeekMulliganPlanner(choose=choose)

        self.assertEqual(planner.choose(opening_hand(coin=True)), (0, 3))
        request = choose.call_args.args[0]
        self.assertEqual([option["id"] for option in request["options"]], list(range(16)))
        self.assertEqual(request["options"][0]["replace_slots"], [])
        self.assertEqual(request["options"][15]["replace_slots"], [1, 2, 3, 4])
        self.assertEqual(request["state"]["my_hand"][0]["current_cost"], 2)
        self.assertTrue(request["state"]["has_coin"])
        serialized = json.dumps(request)
        self.assertNotIn("GAME_005", serialized)
        self.assertNotIn("PRIVATE_", serialized)

    def test_invalid_model_selection_waits_without_clicking_and_can_retry(self):
        for response in (True, "1", 8, -1, deepseek_planner.DecisionUnavailable("超时")):
            with self.subTest(response=response):
                def choose_option(_request):
                    if isinstance(response, Exception):
                        raise response
                    return response

                choose = Mock(side_effect=choose_option)
                planner = deepseek_planner.DeepSeekMulliganPlanner(choose=choose)
                state = opening_hand()
                executor = Mock()
                flow = MulliganFlow(executor, lambda: state, planner.choose)
                with patch.object(deepseek_planner, "monotonic", return_value=100) as clock:
                    self.assertNotEqual(flow.run().status.value, "confirmed")
                    self.assertNotEqual(flow.run().status.value, "confirmed")
                    self.assertEqual(executor.mock_calls, [])
                    choose.assert_called_once()
                    clock.return_value = 120
                    choose.side_effect = None
                    choose.return_value = 4
                    self.assertEqual(flow.run().selected_zero_based_slots, (2,))

    def test_new_game_gets_a_new_decision_for_identical_card_and_entity_ids(self):
        choose = Mock(side_effect=[0, 2])
        planner = deepseek_planner.DeepSeekMulliganPlanner(choose=choose)

        self.assertEqual(planner.choose(opening_hand()), ())
        self.assertEqual(planner.choose(opening_hand(log_revision=75)), ())
        self.assertEqual(planner.choose(opening_hand(game_generation=9)), (1,))
        self.assertEqual(choose.call_count, 2)

    def test_desktop_reuses_the_result_when_confirm_stays_visible(self):
        import FSM_action

        executor = Mock()
        with patch.object(deepseek_planner.DeepSeekClient, "choose", return_value=5) as api, \
                patch.object(FSM_action, "_automation_state", side_effect=opening_hand), \
                patch.multiple(FSM_action, auto_mulligan_flow=None, recommendation_flow=None,
                               recommendation_config=None), \
                patch("builtins.print") as output:
            FSM_action.initialize_recommendation_automation()
            flow = FSM_action.auto_mulligan_flow
            flow.executor = executor
            flow.action_context = nullcontext
            flow.confirm_ready = lambda: True
            flow.first_delay = flow.retry_delay = 0
            self.assertEqual(flow.run().selected_zero_based_slots, (0, 2))
            self.assertEqual(flow.run().selected_zero_based_slots, (0, 2))
        self.assertEqual(executor.replace_starting_card.call_args_list,
                         [call(0, 3, before_click=ANY), call(2, 3, before_click=ANY)])
        self.assertEqual(executor.commit_choose_card.call_count, 2)
        api.assert_called_once()
        self.assertEqual(sum("[SYS] DeepSeek 换牌 " in str(call.args)
                             for call in output.call_args_list), 1)

    def test_mulligan_rechecks_confirm_button_after_one_ocr_miss(self):
        import FSM_action
        from src.flow.mulligan_flow import MulliganResult, MulliganStatus

        opening = opening_hand()
        game_started = opening_hand(game_num_turns_in_play=1)
        snapshot = Mock(side_effect=[opening] * 5 + [game_started])
        confirm = Mock(side_effect=[True, False, True, True])
        flow = Mock()
        flow.run.return_value = MulliganResult(MulliganStatus.CONFIRMED, (0,))
        with patch.multiple(
            FSM_action, auto_mulligan_flow=flow,
            mulligan_delay_generation=opening.game_generation,
            log_state=SimpleNamespace(game_generation=opening.game_generation),
            recommendation_config=SimpleNamespace(mulligan_retry_delay_seconds=0),
            quitting_flag=False, choose_hero_count=0, refresh_snapshot=snapshot,
            confirm_button_present=confirm, print_out=Mock(),
            _wait_confirm_panel_ready=Mock(), _report_mulligan_diagnostic=Mock(),
            _sleep_with_delay=Mock(),
        ), patch.object(FSM_action.time, "sleep"):
            self.assertEqual(FSM_action.ChoosingCardAction(), FSM_action.FSM_BATTLING)
        self.assertEqual(flow.run.call_count, 2)

    def test_desktop_retries_a_replacement_click_refused_by_the_window_guard(self):
        import FSM_action

        click = FSM_action.click
        replace = Mock(side_effect=[False, True])
        confirm = Mock()
        with patch.object(deepseek_planner.DeepSeekClient, "choose", return_value=1), \
                patch.object(FSM_action, "_automation_state", side_effect=opening_hand), \
                patch.multiple(FSM_action, auto_mulligan_flow=None, recommendation_flow=None,
                               recommendation_config=None), \
                patch.multiple(click, click_button=replace, commit_choose_card=confirm,
                               cancel_click=Mock(), park_mouse=Mock(), rand_sleep=Mock(),
                               _display_mapping=Mock(), _to_screen=Mock(return_value=(600, 500))):
            FSM_action.initialize_recommendation_automation()
            flow = FSM_action.auto_mulligan_flow
            flow.confirm_ready = lambda: True
            flow.first_delay = flow.retry_delay = 0

            self.assertIn("RuntimeError", flow.run().diagnostics)
            confirm.assert_not_called()
            self.assertEqual(flow.run().selected_zero_based_slots, (0,))

        self.assertEqual(replace.call_count, 2)
        confirm.assert_called_once()

    def test_hand_or_game_change_during_decision_abandons_every_click(self):
        for new_state, diagnosis in ((opening_hand(game_generation=9), "hand_changed"),
                                      (opening_hand(game_num_turns_in_play=1), "mulligan_stage_changed")):
            with self.subTest(diagnosis=diagnosis):
                state = opening_hand()
                latest = state

                def choose(_state):
                    nonlocal latest
                    latest = new_state
                    return (0,)

                executor = Mock()
                flow = MulliganFlow(executor, lambda: latest, choose)

                self.assertEqual(flow.run().diagnostics, diagnosis)
                self.assertEqual(executor.mock_calls, [])

    def test_mulligan_stops_clicking_when_game_starts_between_slots(self):
        current = opening_hand()

        clicked = []

        def click_slot(index, _count, *, before_click):
            nonlocal current
            before_click()
            clicked.append(index)
            current = opening_hand(game_num_turns_in_play=1)

        executor = Mock()
        executor.replace_starting_card.side_effect = click_slot
        flow = MulliganFlow(executor, lambda: current, lambda _: (0, 2))
        self.assertEqual(flow.run().diagnostics, "mulligan_stage_changed")
        self.assertEqual(clicked, [0])
        executor.commit_choose_card.assert_not_called()

    def test_mulligan_rechecks_stage_after_click_delay(self):
        import click as game_click

        current = opening_hand()

        def finish_mulligan(_seconds):
            nonlocal current
            current = opening_hand(game_num_turns_in_play=1)

        with patch.multiple(game_click, left_click=Mock(), rand_sleep=finish_mulligan):
            flow = MulliganFlow(game_click, lambda: current, lambda _: (0,))
            self.assertEqual(flow.run().diagnostics, "mulligan_stage_changed")
            game_click.left_click.assert_not_called()

    def test_cancellation_during_delay_abandons_every_click(self):
        executor = Mock()
        stopped = False

        def sleep(_):
            nonlocal stopped
            stopped = True

        flow = MulliganFlow(executor, opening_hand, lambda _: (0,), stopped=lambda: stopped,
                            first_delay=1, sleep=sleep)

        self.assertEqual(flow.run().diagnostics, "stopped")
        self.assertEqual(executor.mock_calls, [])

    def test_unavailable_fresh_snapshot_abandons_every_click(self):
        executor = Mock()
        supply = Mock(side_effect=[opening_hand(), opening_hand(),
                                   RuntimeError("power_log_snapshot_unavailable")])
        flow = MulliganFlow(executor, supply, lambda _: (0,))

        self.assertIn("power_log_snapshot_unavailable", flow.run().diagnostics)
        self.assertEqual(executor.mock_calls, [])

    def test_native_source_translates_selected_slots_from_deepseek(self):
        from hslegend.adapters.demo import _snapshot
        from hslegend.adapters.legacy.native_decision import NativeDecisionSource
        from hslegend.application.dto import RecommendationMode

        snapshot = _snapshot(snapshot_id="native-mulligan", revision=72, turn_number=0,
                             is_my_turn=False, is_end=False, with_mulligan=True)
        raw = SimpleNamespace(revision=72, game_generation=snapshot.game_generation,
                              game_num_turns_in_play=0)
        mulligan = deepseek_planner.DeepSeekMulliganPlanner(choose=lambda _: 5)
        source = NativeDecisionSource(lambda: raw, lambda _: opening_hand(), Mock(),
                                      mulligan.choose, lambda: False)

        result = source.recommend(snapshot, RecommendationMode.MULLIGAN)

        self.assertEqual(result.instruction, "替换1号位卡牌\n替换3号位卡牌")
        self.assertEqual(result.snapshot_id, snapshot.snapshot_id)

    def test_native_source_rejects_a_mulligan_reply_after_cancellation(self):
        from hslegend.adapters.demo import _snapshot
        from hslegend.adapters.legacy.native_decision import NativeDecisionSource
        from hslegend.application.dto import RecommendationMode
        from hslegend.application.runtime import OperationCancelled

        snapshot = _snapshot(snapshot_id="native-mulligan", revision=72, turn_number=0,
                             is_my_turn=False, is_end=False, with_mulligan=True)
        raw = SimpleNamespace(revision=72, game_generation=snapshot.game_generation,
                              game_num_turns_in_play=0)
        cancelled = False

        def choose(_state):
            nonlocal cancelled
            cancelled = True
            return (0,)

        source = NativeDecisionSource(lambda: raw, lambda _: opening_hand(), Mock(),
                                      choose, lambda: cancelled)
        with self.assertRaises(OperationCancelled):
            source.recommend(snapshot, RecommendationMode.MULLIGAN)
