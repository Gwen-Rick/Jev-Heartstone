from dataclasses import replace
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import _srcpath  # noqa: F401
from hslegend.adapters.demo import _snapshot
from hslegend.application.dto import RecommendationMode
from hslegend.application.use_cases.turn_intent import TurnIntentParser
from hslegend.domain import ActionKind, SlotRef


class NativeDeepSeekTests(unittest.TestCase):
    def test_onegame_retries_transient_deepseek_errors_before_sending_input(self):
        from hslegend.adapters.legacy.deepseek_planner import DecisionUnavailable
        from hslegend.application.use_cases.one_game import OneGameCommand, OneGameStatus
        from hslegend.bootstrap.fake import build_fake_one_game

        harness = build_fake_one_game()
        recommend = harness.scenario.recommendation.recommend
        called = []

        def temporarily_unavailable(snapshot, mode):
            first_call = mode not in called
            called.append(mode)
            if first_call:
                raise DecisionUnavailable("暂时不可用")
            return recommend(snapshot, mode)

        with patch.object(harness.scenario.recommendation, "recommend", side_effect=temporarily_unavailable):
            result = harness.use_case.execute(OneGameCommand(command_id="retry-native"))
        self.assertEqual(result.status, OneGameStatus.COMPLETED)
        self.assertEqual(called, [RecommendationMode.MULLIGAN] * 2 + [RecommendationMode.TURN] * 2)
        self.assertEqual(result.actions_played, 1)

    def test_onegame_stops_mulligan_retry_at_its_deadline_without_confirming(self):
        from hslegend.adapters.legacy.deepseek_planner import DecisionUnavailable
        from hslegend.application.use_cases.one_game import OneGameCommand
        from hslegend.bootstrap.fake import build_fake_one_game

        harness = build_fake_one_game()
        now = 0.0

        def advance(seconds):
            nonlocal now
            now += seconds

        with (
            patch.object(harness.use_case, "_clock", new=lambda: now),
            patch.object(harness.use_case, "_sleep", new=advance),
            patch.object(harness.scenario.recommendation, "recommend", side_effect=DecisionUnavailable("超时")),
        ):
            result = harness.use_case.execute(OneGameCommand(
                command_id="retry-timeout", mulligan_timeout_seconds=1.0, poll_interval_seconds=0.4,
            ))
        self.assertEqual(result.reason_code, "mulligan_timeout")
        self.assertNotIn("mulligan_confirm", harness.scenario.dispatch.action_types)

    def test_onegame_does_not_retry_a_decision_in_a_new_game(self):
        from hslegend.adapters.legacy.deepseek_planner import DecisionUnavailable
        from hslegend.application.use_cases.one_game import OneGameCommand
        from hslegend.bootstrap.fake import build_fake_one_game

        for mode_to_interrupt, blocked_click in ((RecommendationMode.MULLIGAN, "mulligan_confirm"),
                                                 (RecommendationMode.TURN, "end_turn")):
            with self.subTest(mode=mode_to_interrupt):
                harness = build_fake_one_game()
                recommend = harness.scenario.recommendation.recommend
                called = []

                def switch_game(snapshot, mode):
                    called.append(mode)
                    if mode == mode_to_interrupt and called.count(mode) == 1:
                        harness.scenario.state.replace(replace(
                            snapshot, game_generation=43, log_revision=snapshot.log_revision + 1,
                            snapshot_id="different-game",
                        ))
                        raise DecisionUnavailable("超时")
                    return recommend(snapshot, mode)

                with patch.object(harness.scenario.recommendation, "recommend", side_effect=switch_game):
                    result = harness.use_case.execute(OneGameCommand(command_id="switched-game"))
                self.assertEqual(result.reason_code, "game_generation_changed")
                self.assertNotIn(blocked_click, harness.scenario.dispatch.action_types)

    def test_onegame_refreshes_stale_mulligan_reply_within_same_game(self):
        from hslegend.application.use_cases.one_game import OneGameCommand, OneGameStatus
        from hslegend.bootstrap.fake import build_fake_one_game

        harness = build_fake_one_game()
        recommend = harness.scenario.recommendation.recommend
        dispatch = harness.scenario.dispatch
        dispatch._turn = replace(dispatch._turn, log_revision=3)
        dispatch._result = replace(dispatch._result, log_revision=4)
        requests = []

        def refresh_log(snapshot, mode):
            if mode is RecommendationMode.MULLIGAN:
                if not requests:
                    harness.scenario.state.replace(replace(snapshot, log_revision=2, snapshot_id="new-log"))
                requests.append(snapshot.log_revision)
            return recommend(snapshot, mode)

        with patch.object(harness.scenario.recommendation, "recommend", side_effect=refresh_log):
            result = harness.use_case.execute(OneGameCommand(command_id="retry-stale"))
        self.assertEqual(result.status, OneGameStatus.COMPLETED)
        self.assertEqual(requests, [1, 2])
        self.assertEqual(dispatch.action_types.count("mulligan_confirm"), 1)

    def test_native_mulligan_reports_guarded_click_as_failed(self):
        import click as game_click
        from hslegend.adapters.legacy.input import LegacyClickActionDispatcher
        from hslegend.application.dto import DispatchStatus
        from hslegend.domain.actions import ActionIntent, PlanStep

        snapshot = _snapshot(snapshot_id="native-mulligan", revision=5, turn_number=0,
                             is_my_turn=False, is_end=False, with_mulligan=True)
        dispatcher = LegacyClickActionDispatcher(game_click)
        source = snapshot.my_player.hand[0]
        with patch.multiple(game_click, left_click=Mock(return_value=False), rand_sleep=Mock()):
            for intent in (ActionIntent("mulligan_replace", source=source, choice_index=0),
                           ActionIntent("mulligan_confirm")):
                with self.subTest(action=intent.action_type):
                    result = dispatcher.dispatch(PlanStep("mulligan", intent), snapshot, timeout_seconds=1)
                    self.assertEqual(result.status, DispatchStatus.FAILED)

    def test_standalone_builder_requires_deepseek_key_before_opening_game_ports(self):
        from hslegend.adapters.legacy import deepseek_planner, factory

        stop = SimpleNamespace(is_cancelled=lambda: False)
        with (
            patch.object(deepseek_planner, "has_api_key", return_value=False),
            patch.object(factory, "legacy_paths") as paths,
            self.assertRaisesRegex(RuntimeError, "DeepSeek"),
        ):
            factory.build_native_ports(stop, runtime=SimpleNamespace())
        paths.assert_not_called()

    def test_native_snapshot_accepts_unknown_deck_cards_without_positions(self):
        from hslegend.adapters.legacy.powerlog import LegacyLogStateSnapshotMapper, LegacyPowerLogPump

        hero = {"ZONE": "PLAY", "CARDTYPE": "HERO", "HEALTH": "30"}
        raw = SimpleNamespace(
            available=True, revision=5, game_generation=42, game_num_turns_in_play=3,
            is_my_turn=True, is_end=False, game_step="MAIN_ACTION",
            my_player_id="1", oppo_player_id="2", player_id_map_dict={"1":"1", "2":"2"},
            entity_dict={
                "1": SimpleNamespace(tag_dict={"RESOURCES":"3"}),
                "2": SimpleNamespace(tag_dict={"RESOURCES":"2"}),
                "3": SimpleNamespace(card_id="HERO_01", tag_dict=hero | {"CONTROLLER":"1"}),
                "4": SimpleNamespace(card_id="HERO_02", tag_dict=hero | {"CONTROLLER":"2"}),
                "5": SimpleNamespace(card_id="", tag_dict={"ZONE":"DECK", "CONTROLLER":"1"}),
            },
        )
        mapper = LegacyLogStateSnapshotMapper(LegacyPowerLogPump((), state=raw))
        snapshot = mapper._map_state(raw)
        self.assertEqual(snapshot.my_player.deck[0].card_id, "")
        self.assertEqual(snapshot.my_player.deck[0].zone_pos, 0)

    def test_native_recommendation_preserves_snapshot_and_target(self):
        try:
            from hslegend.adapters.legacy.native_decision import NativeDecisionSource
        except ImportError as exc:
            self.fail(f"Native DeepSeek source is missing: {exc}")
        snapshot = _snapshot(snapshot_id="native-test", revision=5, turn_number=3,
                             is_my_turn=True, is_end=False)
        raw = SimpleNamespace(revision=5, game_generation=42, game_num_turns_in_play=3)
        state = SimpleNamespace(my_last_mana=2)
        action = SimpleNamespace(action=ActionKind.PLAY_CARD, card_type="SPELL",
                                 source=SlotRef("hand", "friendly", 2),
                                 target=SlotRef("hero", "enemy"), destination=None,
                                 choice_name=None, choice_card_id=None)
        planner = Mock()
        planner.plan.return_value = ([action], None)
        source = NativeDecisionSource(lambda: raw, lambda _: state, planner,
                                      lambda _: (1,), Mock(return_value=False))
        result = source.recommend(snapshot, RecommendationMode.TURN)
        intent = TurnIntentParser().parse(snapshot, result.instruction)
        self.assertEqual(result.snapshot_id, snapshot.snapshot_id)
        self.assertEqual(intent.source.entity_id, 102)
        self.assertEqual(intent.target.entity_id, 2)
        self.assertEqual(state.log_revision, 5)
        mulligan = source.recommend(snapshot, RecommendationMode.MULLIGAN)
        self.assertEqual(mulligan.instruction, "替换2号位卡牌")
        raw.revision = 6
        with self.assertRaisesRegex(RuntimeError, "stale"):
            source.recommend(snapshot, RecommendationMode.TURN)
        self.assertEqual(planner.plan.call_count, 1)

    def test_standalone_command_does_not_send_an_unexecutable_discover_request(self):
        from hslegend.adapters.legacy.native_decision import NativeDecisionSource

        snapshot = _snapshot(snapshot_id="native-test", revision=5, turn_number=3,
                             is_my_turn=True, is_end=False)
        raw = SimpleNamespace(revision=5, game_generation=42, game_num_turns_in_play=3)
        state = SimpleNamespace(discover_choice_count=3, my_last_mana=2)
        planner = Mock()
        source = NativeDecisionSource(lambda: raw, lambda _: state, planner,
                                      lambda _: (), lambda: False)
        with self.assertRaisesRegex(RuntimeError, "native_choice_action_unsupported"):
            source.recommend(snapshot, RecommendationMode.TURN)
        planner.plan.assert_not_called()
