from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import _srcpath  # noqa: F401
from hslegend.adapters.legacy.deepseek_planner import (
    DecisionUnavailable,
    DeepSeekStrategyPlanner,
)
from search.ai_action import AiSlot
from hslegend.adapters.legacy.recommendation import (
    RecommendationStateError,
    adapt_action,
)
from hslegend.application.recommendation_flow import RecommendationFlow
from hslegend.domain import ActionKind
from log_op import parse_line
from log_state import LogState, update_state


def discover_state(**overrides):
    return SimpleNamespace(**(dict(
        is_my_turn=True, is_end=False, game_num_turns_in_play=5, log_revision=22,
        game_generation=1, session_id="test", my_last_mana=2, my_hand_cards=[],
        my_minions=[], my_locations=[], oppo_minions=[], oppo_locations=[],
        my_hero=None, oppo_hero=None, discover_choice_count=3,
        general_choice_id="12", general_choice_visible=True,
        general_choice_source_card_id="VAC_430", general_choice_max_picks=1,
        general_choice_cards={0: "VAC_924", 1: "CORE_EX1_238", 2: "VAC_938"},
        general_choice_entity_ids={0: "31", 1: "32", 2: "33"},
    ) | overrides))


class DeepSeekDiscoverTests(unittest.TestCase):
    def test_log_distinguishes_wait_begin_and_resolve_and_records_source(self):
        raw = LogState()
        raw.my_player_id = "1"
        prefix = "D 18:44:05.2243523 "
        intro = "GameState.DebugPrintEntityChoices() - "
        hud = "ChoiceCardMgr.WaitThenShowChoices() - id=12 "

        def apply(message):
            event = parse_line(prefix + message)
            self.assertIsNotNone(event, message)
            update_state(raw, event)

        apply(intro + "id=12 Player=Test#1234 TaskList=315 ChoiceType=GENERAL CountMin=1 CountMax=1")
        apply(intro + "  Source=[entityName=测试 id=8 zone=PLAY zonePos=0 cardId=VAC_430 player=1]")
        for index, card in enumerate(("VAC_924", "CORE_EX1_238", "VAC_938")):
            apply(intro + f"  Entities[{index}]=[entityName=test id={31 + index} "
                          f"zone=SETASIDE zonePos=0 cardId={card} player=1]")
        apply(hud + "WAIT for taskList 315")
        self.assertFalse(raw.general_choice_visible)
        self.assertEqual(raw.general_choice_source_card_id, "VAC_430")
        self.assertEqual(raw.general_choice_max_picks, 1)
        apply(hud + "BEGIN")
        self.assertTrue(raw.general_choice_visible)
        self.assertEqual(raw.discover_choice_count, 3)
        apply("GameState.SendChoices() - id=12 ChoiceType=GENERAL")
        self.assertIsNone(raw.general_choice_source_card_id)
        self.assertFalse(raw.general_choice_visible)

    def test_model_picks_one_visible_card_and_adapter_binds_its_entity(self):
        choose = Mock(return_value=2)
        plan = DeepSeekStrategyPlanner(choose_discover=choose)
        state = discover_state()
        actions, _ = plan.plan_for_modal(state, state.my_last_mana)
        action, = actions
        self.assertIs(action.action, ActionKind.CHOOSE_DISCOVER)
        self.assertEqual(action.source.index, 2)
        self.assertIsNone(action.target)
        request = choose.call_args.args[0]
        self.assertEqual([option["id"] for option in request["options"]], [1, 2, 3])
        self.assertEqual(request["options"][1]["card"]["name"], "闪电箭")
        self.assertEqual(request["state"]["mana"], 2)
        binding = adapt_action(action, state)
        self.assertEqual(binding.postcondition, "discover_panel_resolved")
        adapted = binding.manual_action
        self.assertEqual(adapted.choice_index, 1)
        self.assertEqual(adapted.choice_entity_id, "32")
        self.assertIsNone(adapted.target)
        self.assertIn("闪电箭", plan.take_execution_message(action))
        changed = discover_state(general_choice_entity_ids={0: "41", 1: "42", 2: "43"})
        with self.assertRaises(RecommendationStateError):
            adapt_action(action, changed)

    def test_model_choice_is_cached_for_revision_churn_and_resets_on_new_panel(self):
        choose = Mock(side_effect=(2, 3))
        plan = DeepSeekStrategyPlanner(choose_discover=choose)
        for revision in (22, 23):
            actions, _ = plan.plan(discover_state(log_revision=revision), 2)
            self.assertEqual(actions[0].source.index, 2)
            self.assertEqual(actions[0].log_revision, revision)
        actions, _ = plan.plan(discover_state(general_choice_id="13"), 2)
        self.assertEqual(actions[0].source.index, 3)
        self.assertEqual(choose.call_count, 2)

    def test_pre_animation_and_multiple_pick_panels_do_not_call_model(self):
        choose = Mock()
        plan = DeepSeekStrategyPlanner(choose_discover=choose)
        self.assertEqual(plan.plan_for_modal(
            discover_state(general_choice_visible=False), 2), ([], None))
        self.assertEqual(plan.plan_for_modal(
            discover_state(general_choice_max_picks=2), 2), ([], None))
        choose.assert_not_called()

    def test_api_failure_waits_and_retries_without_local_selection(self):
        choose = Mock(side_effect=(DecisionUnavailable("超时"), 2))
        plan = DeepSeekStrategyPlanner(choose_discover=choose)
        state = discover_state()
        with patch("hslegend.adapters.legacy.deepseek_planner.monotonic", return_value=100) as clock:
            for _ in range(2):
                self.assertEqual(plan.plan(state, 2), ([], None))
            choose.assert_called_once()
            clock.return_value = 120
            actions, _ = plan.plan(state, 2)
            self.assertEqual(actions[0].source.index, 2)
            self.assertIsNone(actions[0].target)
            self.assertEqual(choose.call_count, 2)

    def test_cards_that_do_not_require_a_followup_target_just_click_a_slot(self):
        for card_id in ("ETC_532", "TTN_476", "TTN_845", "TOT_341"):
            with self.subTest(card_id=card_id):
                choose = Mock(return_value=2)
                plan = DeepSeekStrategyPlanner(choose_discover=choose)
                actions, _ = plan.plan_for_modal(discover_state(general_choice_source_card_id=card_id), 2)
                self.assertIsNone(actions[0].target)
                choose.assert_called_once()

        for card_id in ("DMF_088", "TTN_302", "YOG_507", "UNG_088"):
            with self.subTest(card_id=card_id):
                choose = Mock(return_value=2)
                plan = DeepSeekStrategyPlanner(choose_discover=choose)
                actions, _ = plan.plan_for_modal(discover_state(general_choice_source_card_id=card_id), 2)
                self.assertEqual(actions[0].source.index, 2)
                self.assertIsNone(actions[0].target)
                choose.assert_called_once()

    def test_assemble_uses_its_own_click_sequence(self):
        for source in ("BE_740", "BE_044", "BE_087"):
            with self.subTest(source=source):
                plan = DeepSeekStrategyPlanner(choose_discover=Mock(return_value=4))
                state = discover_state(
                    discover_choice_count=4, general_choice_source_card_id=source,
                    general_choice_cards={0: "TIME_100", 1: "TIME_100", 2: "CORE_KAR_061", 3: "CORE_KAR_061"},
                    general_choice_entity_ids={0: "31", 1: "32", 2: "33", 3: "34"},
                )
                actions, _ = plan.plan_for_modal(state, 2)
                self.assertEqual(actions[0].action, ActionKind.ASSEMBLE_CHOICE)
                self.assertEqual(adapt_action(actions[0], state).manual_action.choice_index, 3)

    def test_immediately_cast_spell_has_a_model_candidate_with_its_target(self):
        plan = DeepSeekStrategyPlanner(choose_discover=Mock(return_value=2))
        state = discover_state(general_choice_source_card_id="REV_311t")
        with patch("hslegend.adapters.legacy.deepseek_planner.choice_spell_targets",
                   return_value=((AiSlot("hero", "enemy"),), True)):
            actions, _ = plan.plan_for_modal(state, 2)
        self.assertEqual(actions[0].source.index, 2)
        self.assertEqual(actions[0].target.kind, "hero")

    def test_immediate_effect_menu_includes_recruit_target_for_bob(self):
        choose = Mock(return_value=2)
        plan = DeepSeekStrategyPlanner(choose_discover=choose)
        enemy = SimpleNamespace(entity_id="90", zone_pos=1)
        state = discover_state(
            discover_choice_count=4, general_choice_source_card_id="BG31_BOB",
            general_choice_cards={0: "BG31_BOBt", 1: "BG31_BOBt2", 2: "BG31_BOBt3", 3: "BG31_BOBt4"},
            general_choice_entity_ids={0: "31", 1: "32", 2: "33", 3: "34"},
            oppo_minions=[enemy],
        )
        actions, _ = plan.plan_for_modal(state, 2)
        binding = adapt_action(actions[0], state)
        self.assertEqual(binding.target_entity_id, "90")
        self.assertEqual(binding.manual_action.choice_index, 1)

    def test_cached_panel_does_not_retarget_a_replaced_minion_in_the_same_slot(self):
        choose = Mock(side_effect=(2, 1))
        plan = DeepSeekStrategyPlanner(choose_discover=choose)
        cards = {0: "BG31_BOBt", 1: "BG31_BOBt2", 2: "BG31_BOBt3", 3: "BG31_BOBt4"}
        def state(entity_id):
            return discover_state(
                discover_choice_count=4, general_choice_source_card_id="BG31_BOB",
                general_choice_cards=cards,
                general_choice_entity_ids={0: "31", 1: "32", 2: "33", 3: "34"},
                oppo_minions=[SimpleNamespace(entity_id=entity_id, zone_pos=1)],
            )
        first, _ = plan.plan_for_modal(state("90"), 2)
        second, _ = plan.plan_for_modal(state("91"), 2)
        self.assertEqual(first[0].target_entity_id, "90")
        self.assertEqual(second[0].source.index, 1)
        self.assertIsNone(second[0].target)
        self.assertEqual(choose.call_count, 2)

    def test_triggered_cthun_option_keeps_its_target(self):
        choose = Mock(return_value=3)
        plan = DeepSeekStrategyPlanner(choose_discover=choose)
        state = discover_state(
            discover_choice_count=4, general_choice_source_card_id="BE_EVENT_107",
            general_choice_cards={i: f"BE_013t{i + 1}" for i in range(4)},
            general_choice_entity_ids={i: str(160 + i) for i in range(4)},
            oppo_minions=[SimpleNamespace(entity_id="108", zone_pos=1)],
        )
        actions, _ = plan.plan_for_modal(state, 2)
        self.assertEqual(actions[0].choice_card_id, "BE_013t3")
        self.assertEqual(adapt_action(actions[0], state).target_entity_id, "108")

    def test_new_panel_confirms_previous_choice_even_without_hand_change(self):
        before = discover_state(general_choice_id="12")
        same_panel = discover_state(my_hand_cards=[SimpleNamespace(entity_id="added")])
        after = discover_state(general_choice_id="13")
        confirmed = RecommendationFlow._postcondition
        self.assertFalse(confirmed("discover_panel_resolved", before, same_panel))
        self.assertTrue(confirmed("discover_panel_resolved", before, after))
        self.assertTrue(confirmed("choice_resolved", before, after))
