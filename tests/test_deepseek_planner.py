import json
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import _srcpath  # noqa: F401
import config
from hslegend.domain import ActionKind, SlotRef
from search.ai_action import AiAction, AiSlot


class DeepSeekPlannerTests(unittest.TestCase):
    def feature(self):
        try:
            from hslegend.adapters.legacy import deepseek_planner
        except ImportError as exc:
            self.fail(f"DeepSeek strategy is not available: {exc}")
        return deepseek_planner

    @staticmethod
    def state(**values):
        defaults = dict(
            is_my_turn=True, is_end=False, game_num_turns_in_play=3,
            log_revision=22, my_hand_cards=[], my_minions=[], oppo_minions=[],
            my_hero=None, oppo_hero=None, my_last_mana=4,
        )
        return SimpleNamespace(**(defaults | values))

    @staticmethod
    def attack():
        return AiAction(
            ActionKind.ATTACK, "我方1号随从攻击敌方英雄",
            source=AiSlot("board_slot", "friendly", 1),
            target=AiSlot("hero", "enemy"), entity_id="25",
        )

    def test_saved_strategies_and_defaults_resolve_to_deepseek(self):
        for key in (None, "hsbox", "通用", "任务牧", "deepseek"):
            with self.subTest(key=key), patch.object(config, "_load_ui_config", return_value={
                "strategy": key, "joint": True, "box_dom": {"enabled": True},
            }):
                self.assertEqual(config.strategy_setting(), "deepseek")
        self.assertEqual(config.strategy_choices(), {"deepseek": "DeepSeek Jev 模式"})

    def test_calibration_exposes_only_game_regions(self):
        from screen_regions import calibration_targets, screenshot_regions

        for regions in (calibration_targets(), screenshot_regions()):
            keys = {region["key"] for region in regions}
            self.assertTrue({"mulligan_confirm", "turn_end_button"} <= keys)
            self.assertFalse({"recommendation", "mulligan_recommendation",
                              "win_rate", "win_rate_wide"} & keys)

    def test_onegame_readiness_requires_only_hearthstone_process(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from hslegend.adapters.legacy.preflight import PreflightProbes, run_preflight

        with TemporaryDirectory() as folder:
            log = Path(folder) / "Power.log"
            log.touch()
            result = run_preflight(0, PreflightProbes(
                runtime=lambda: folder, identity=lambda: ("Tester#1234", folder),
                power_log=lambda _: log, processes=lambda: ("Hearthstone.exe",),
                ui=lambda: {"foreground": True, "phase": "deck_select"},
                is_admin=lambda: True, deck_slot=lambda _: (10, 10),
            ))
        self.assertTrue(result.ok, result.checks)

    def test_match_uses_deepseek_without_recommendation_readers(self):
        from importlib import import_module
        import FSM_action

        with patch.object(config, "_load_ui_config", return_value={
            "strategy": "hsbox", "box_dom": {"enabled": True},
        }):
            FSM_action.initialize_recommendation_automation()
        with self.assertRaises(ModuleNotFoundError):
            import_module("src.box_api.launcher")
        flow = FSM_action.recommendation_flow
        self.assertIsInstance(flow.planner, self.feature().DeepSeekStrategyPlanner)
        self.assertFalse(hasattr(flow, "reader"))

    def test_mulligan_readiness_handles_empty_ocr_and_recognizes_traditional_chinese(self):
        import FSM_action

        with patch.object(FSM_action, "_ocr_lines", return_value=None):
            self.assertFalse(FSM_action.confirm_button_present())
        with patch.object(FSM_action, "_ocr_lines", return_value=[
            SimpleNamespace(text="確認", confidence=0.99),
        ]):
            self.assertTrue(FSM_action.confirm_button_present())

    def test_ids_match_the_four_action_families(self):
        feature = self.feature()
        self.assertEqual(feature.action_id(self.attack()), 15)
        self.assertEqual(feature.action_id(AiAction.end_turn()), 234)
        play = AiAction(ActionKind.PLAY_CARD, "", source=AiSlot("hand", "friendly", 4),
                        target=AiSlot("board_slot", "enemy", 2))
        self.assertEqual(feature.action_id(play), 124)
        power = AiAction(ActionKind.USE_HERO_POWER, "", source=AiSlot("hero_power", "friendly"),
                         target=AiSlot("hero", "friendly"))
        self.assertEqual(feature.action_id(power), 250)
        self.assertIsNone(feature.action_id(AiAction(ActionKind.PLAY_CARD, "", source=play.source,
                                                     choice_name="抉择")))

    def test_model_picks_existing_candidate_and_payload_excludes_player_names(self):
        feature = self.feature()
        choose = Mock(return_value=15)
        source = SimpleNamespace(card_id="EX1_001", entity_id="25", zone_pos=1, attack=2, health=3)
        victim = SimpleNamespace(card_id="HERO_01", entity_id="702", health=15, armor=2)
        state = self.state(my_minions=[source], oppo_hero=victim, my_name="PRIVATE_PLAYER")
        with patch.object(feature, "candidate_actions", return_value=[self.attack()]):
            planner = feature.DeepSeekStrategyPlanner(choose=choose)
            actions, score = planner.plan(state, 4)
        self.assertIsNone(score)
        self.assertEqual(actions[0].target, SlotRef("hero", "enemy"))
        self.assertEqual(actions[0].target_entity_id, "702")
        self.assertEqual(actions[0].log_revision, 22)
        prompt = choose.call_args.args[0]
        self.assertEqual([item["id"] for item in prompt["options"]], [15, 234])
        self.assertEqual(prompt["state"]["enemy_hero"]["health"], 15)
        self.assertNotIn("PRIVATE_PLAYER", json.dumps(prompt))

    def test_local_only_candidate_is_not_published_as_a_deepseek_reply(self):
        feature = self.feature()
        choose = Mock()
        with patch.object(feature, "candidate_actions", return_value=[AiAction.end_turn()]), \
                patch("builtins.print") as log:
            actions, _ = feature.DeepSeekStrategyPlanner(choose=choose).plan(self.state(), 4)
        self.assertEqual(actions[0].action, ActionKind.END_TURN)
        choose.assert_not_called()
        self.assertFalse(any("DeepSeek #" in str(call.args) for call in log.call_args_list))

    def test_model_gets_both_open_face_attacks_and_end_turn(self):
        feature = self.feature()
        first = self.attack()
        second = AiAction(
            ActionKind.ATTACK, "我方2号随从攻击敌方英雄",
            source=AiSlot("board_slot", "friendly", 2),
            target=AiSlot("hero", "enemy"), entity_id="26",
        )
        state = self.state(
            my_minions=[SimpleNamespace(zone_pos=1, entity_id="25", attack=2),
                        SimpleNamespace(zone_pos=2, entity_id="26", attack=3)],
            oppo_hero=SimpleNamespace(entity_id="2"), oppo_secret_count=0,
        )
        choose = Mock(return_value=23)
        with patch.object(feature, "candidate_actions", return_value=[first, second]):
            actions, _ = feature.DeepSeekStrategyPlanner(choose=choose).plan(state, 0)
        request = choose.call_args.args[0]
        self.assertEqual([item["id"] for item in request["options"]], [15, 23, 234])
        self.assertEqual(request["face_attack_opportunity"], {
            "attacks": [{"id": 15, "attack": 2}, {"id": 23, "attack": 3}],
            "total_attack_once": 5,
        })
        choose.assert_called_once()
        self.assertEqual(actions[0].entity_id, "26")

    def test_end_turn_is_available_alongside_other_actions(self):
        feature = self.feature()
        attack = self.attack()
        state = self.state(
            my_minions=[SimpleNamespace(zone_pos=1, entity_id="25", attack=2)],
            oppo_hero=SimpleNamespace(entity_id="2"), oppo_secret_count=0,
        )
        cases = {
            "secret": ({"oppo_secret_count": 1}, [attack]),
            "enemy minion": ({"oppo_minions": [SimpleNamespace(zone_pos=1, entity_id="26")]}, [attack]),
            "enemy immune": ({"oppo_hero": SimpleNamespace(entity_id="2", immune=True)}, [attack]),
            "other decisions": ({}, [attack, AiAction(ActionKind.USE_HERO_POWER, "使用英雄技能",
                                                      source=AiSlot("hero_power", "friendly"))]),
        }
        for reason, (changes, actions) in cases.items():
            with self.subTest(reason=reason):
                current = SimpleNamespace(**(vars(state) | changes))
                choose = Mock(return_value=234)
                with patch.object(feature, "candidate_actions", return_value=actions):
                    result, _ = feature.DeepSeekStrategyPlanner(choose=choose).plan(current, 0)
                self.assertEqual(result[0].action, ActionKind.END_TURN)
                self.assertIn(234, [item["id"] for item in choose.call_args.args[0]["options"]])

    def test_blocked_attack_is_not_offered(self):
        feature = self.feature()
        state = self.state(
            my_minions=[SimpleNamespace(zone_pos=1, entity_id="25", attack=2)],
            oppo_hero=SimpleNamespace(entity_id="2"), oppo_secret_count=0,
            blocked_action_keys={("attack", "25", "2", "")},
        )
        choose = Mock()
        with patch.object(feature, "candidate_actions", return_value=[self.attack()]):
            result, _ = feature.DeepSeekStrategyPlanner(choose=choose).plan(state, 0)
        self.assertEqual(result[0].action, ActionKind.END_TURN)
        choose.assert_not_called()

    def test_open_face_attacks_wait_when_api_fails_or_is_on_cooldown(self):
        feature = self.feature()
        first = self.attack()
        second = AiAction(
            ActionKind.ATTACK, "我方2号随从攻击敌方英雄",
            source=AiSlot("board_slot", "friendly", 2),
            target=AiSlot("hero", "enemy"), entity_id="26",
        )
        state = self.state(
            my_minions=[SimpleNamespace(zone_pos=1, entity_id="25", attack=2),
                        SimpleNamespace(zone_pos=2, entity_id="26", attack=3)],
            oppo_hero=SimpleNamespace(entity_id="2"), oppo_secret_count=0,
        )
        choose = Mock(side_effect=feature.DecisionUnavailable("超时"))
        planner = feature.DeepSeekStrategyPlanner(choose=choose)
        with patch.object(feature, "candidate_actions", return_value=[first, second]):
            for _ in range(2):
                actions, _ = planner.plan(state, 0)
                self.assertEqual(actions, [])
        choose.assert_called_once()

    def test_unknown_selection_waits_and_cools_down(self):
        feature = self.feature()
        choose = Mock(return_value=64)
        state = self.state(my_minions=[SimpleNamespace(zone_pos=1, entity_id="25")],
                           oppo_hero=SimpleNamespace(entity_id="2"))
        with patch.object(feature, "candidate_actions", return_value=[self.attack()]):
            planner = feature.DeepSeekStrategyPlanner(choose=choose)
            self.assertEqual(planner.plan(state, 4), ([], None))
            self.assertEqual(planner.plan(state, 4), ([], None))
        self.assertEqual(choose.call_count, 1)

    def test_modal_and_stop_skip_network(self):
        feature = self.feature()
        choose = Mock()
        planner = feature.DeepSeekStrategyPlanner(choose=choose, choose_discover=choose)
        self.assertEqual(planner.plan(self.state(is_my_turn=False, discover_choice_count=3), 4), ([], None))
        self.assertEqual(planner.plan(self.state(), 4, stopped=lambda: True), ([], None))
        choose.assert_not_called()

    def test_http_requires_exact_option_number(self):
        feature = self.feature()
        response = Mock()
        response.status_code = 200
        response.json.return_value = {"choices": [{"finish_reason": "stop", "message": {"content": " 234\n"}}]}
        transport = Mock(return_value=response)
        client = feature.DeepSeekClient(api_key="test-key", post=transport)
        self.assertEqual(client.choose({"options": [{"id": 234}]}), 234)
        self.assertEqual(transport.call_args.kwargs["json"]["thinking"], {"type": "disabled"})
        self.assertFalse(transport.call_args.kwargs["allow_redirects"])
        response.json.return_value["choices"][0]["message"]["content"] = "选 234"
        with self.assertRaises(feature.DecisionUnavailable):
            client.choose({"options": [{"id": 234}]})

    def test_current_client_target_error_excludes_candidate(self):
        feature = self.feature()
        from log_op import parse_line
        from log_state import LogState, update_state

        log = LogState()
        prefix = "D 18:00:00.0000000 GameState.DebugPrintOptions() - "
        for line in (
            "id=10",
            "  option 1 type=POWER mainEntity=[entityName=A id=25 zone=PLAY zonePos=1 cardId=EX1_001 player=1] error=NONE errorParam=",
            "    target 0 entity=[entityName=B id=702 zone=PLAY zonePos=0 cardId=HERO_01 player=2] error=REQ_TARGET_TAUNTER errorParam=",
        ):
            event = parse_line(prefix + line)
            if event is not None:
                update_state(log, event)
        source = SimpleNamespace(card_id="EX1_001", entity_id="25", zone_pos=1, attack=2, health=3)
        state = self.state(my_minions=[source], oppo_hero=SimpleNamespace(entity_id="702"),
                           power_options=log.power_options)
        choose = Mock(return_value=15)
        with patch.object(feature, "candidate_actions", return_value=[self.attack()]):
            actions, _ = feature.DeepSeekStrategyPlanner(choose=choose).plan(state, 4)
        choose.assert_not_called()
        self.assertEqual(actions[0].action, ActionKind.END_TURN)

    def test_environment_key_overrides_windows_credential(self):
        feature = self.feature()
        with patch.dict("os.environ", {"DEEPSEEK_API_KEY": "environment-key"}):
            with patch.object(feature, "_read_windows_key", return_value="stored-key") as stored:
                self.assertEqual(feature._configured_key(), "environment-key")
                stored.assert_not_called()
        with patch.dict("os.environ", {"DEEPSEEK_API_KEY": ""}):
            with patch.object(feature, "_read_windows_key", return_value="stored-key"):
                self.assertEqual(feature._configured_key(), "stored-key")

    def test_windows_credential_decodes_win32cred_string_storage(self):
        feature = self.feature()
        with patch("win32cred.CredRead", return_value={"CredentialBlob": "test-key".encode("utf-16-le")}):
            self.assertEqual(feature._read_windows_key(), "test-key")

    def test_desktop_key_uses_the_same_windows_credential_as_the_planner(self):
        import win32cred

        feature = self.feature()
        with (
            patch.dict("os.environ", {"DEEPSEEK_API_KEY": ""}),
            patch.object(win32cred, "CredWrite") as write,
            patch.object(win32cred, "CredRead",
                         side_effect=lambda *_: {
                             "CredentialBlob": write.call_args.args[0]["CredentialBlob"].encode("utf-16-le"),
                         }) as read,
        ):
            feature.save_windows_api_key("  sk-test-only  ")
            self.assertEqual(feature._configured_key(), "sk-test-only")
            self.assertEqual(feature.configured_api_key_source(), "windows")
        credential, flags = write.call_args.args
        self.assertEqual(credential["TargetName"], feature.CREDENTIAL_TARGET)
        self.assertEqual(credential["Persist"], win32cred.CRED_PERSIST_LOCAL_MACHINE)
        self.assertEqual(flags, 0)
        read.assert_called_with(feature.CREDENTIAL_TARGET, win32cred.CRED_TYPE_GENERIC, 0)

    def test_desktop_key_validation_rejects_invalid_input_without_overwriting(self):
        feature = self.feature()
        with patch("win32cred.CredWrite") as write:
            for value in ("  ", "two words", "first\nsecond"):
                with self.subTest(value=value), self.assertRaises(ValueError):
                    feature.save_windows_api_key(value)
        write.assert_not_called()

    def test_client_list_can_supply_target_omitted_by_search(self):
        feature = self.feature()
        hero = SimpleNamespace(entity_id="702", cardtype="HERO", max_health=30,
                               damage=19, armor=4, health=15)
        power_card = SimpleNamespace(entity_id="7", current_cost=2)
        power = AiAction(ActionKind.USE_HERO_POWER, "使用英雄技能",
                         source=AiSlot("hero_power", "friendly"), entity_id="7")
        state = self.state(oppo_hero=hero, my_hero_power=power_card, power_options={
            "7": {"option_type": "POWER", "error": "REQ_TARGET_TO_PLAY", "targets": {"702": "NONE"}},
        })
        choose = Mock(return_value=251)
        with patch.object(feature, "candidate_actions", return_value=[power]):
            actions, _ = feature.DeepSeekStrategyPlanner(choose=choose).plan(state, 4)
        self.assertEqual(actions[0].target, SlotRef("hero", "enemy"))
        enemy = choose.call_args.args[0]["state"]["enemy_hero"]
        self.assertEqual((enemy["health"], enemy["armor"]), (11, 4))

    def test_logged_target_keeps_affordable_spell_available_without_friendly_minions(self):
        feature = self.feature()
        spell = SimpleNamespace(card_id="DEEP_025", entity_id="151", cardtype="SPELL", current_cost=5)
        enemy = SimpleNamespace(entity_id="51", zone_pos=1)
        state = self.state(my_hand_cards=[spell], my_last_mana=8, oppo_minions=[enemy], power_options={
            "151": {"option_type": "POWER", "error": "NONE", "targets": {"51": "NONE"}},
        })
        choose = Mock(return_value=72)
        actions, _ = feature.DeepSeekStrategyPlanner(choose=choose).plan(state, 8)
        self.assertEqual([item["id"] for item in choose.call_args.args[0]["options"]], [72, 234])
        self.assertEqual(actions[0].entity_id, "151")
        self.assertEqual(actions[0].target_entity_id, "51")

    def test_logged_target_does_not_duplicate_an_inferred_target(self):
        feature = self.feature()
        spell = SimpleNamespace(card_id="DEEP_025", entity_id="151", cardtype="SPELL", current_cost=5)
        friendly = SimpleNamespace(entity_id="145", zone_pos=1)
        state = self.state(my_hand_cards=[spell], my_last_mana=8, my_minions=[friendly], power_options={
            "151": {"option_type": "POWER", "error": "NONE", "targets": {"145": "NONE"}},
        })
        choose = Mock(return_value=65)
        feature.DeepSeekStrategyPlanner(choose=choose).plan(state, 8)
        self.assertEqual([item["id"] for item in choose.call_args.args[0]["options"]], [65, 234])

    def test_logged_targets_prevent_targetless_spell_candidate(self):
        feature = self.feature()
        spell = SimpleNamespace(card_id="NEW_TEST_SPELL", entity_id="151", cardtype="SPELL", current_cost=5)
        enemy = SimpleNamespace(entity_id="51", zone_pos=1)
        state = self.state(my_hand_cards=[spell], my_last_mana=8, oppo_minions=[enemy], power_options={
            "151": {"option_type": "POWER", "error": "NONE", "targets": {"51": "NONE"}},
        })
        choose = Mock(return_value=72)
        feature.DeepSeekStrategyPlanner(choose=choose).plan(state, 8)
        self.assertEqual([item["id"] for item in choose.call_args.args[0]["options"]], [72, 234])

    def test_location_gets_its_own_model_candidate(self):
        feature = self.feature()
        other = AiAction(ActionKind.USE_LOCATION, "使用地标", AiSlot("board_slot", "friendly", 1))
        choose = Mock(return_value=252)
        with patch.object(feature, "candidate_actions", return_value=[self.attack(), other]):
            actions, _ = feature.DeepSeekStrategyPlanner(choose=choose).plan(self.state(), 4)
        self.assertEqual(actions[0].action, ActionKind.USE_LOCATION)
        self.assertEqual(choose.call_count, 1)

    def test_modal_probe_uses_local_planner_and_does_not_click(self):
        feature = self.feature()
        from hslegend.application.recommendation_flow import RecommendationFlow

        choose, controller = Mock(), Mock()
        planner = feature.DeepSeekStrategyPlanner(choose=choose)
        state = self.state()
        flow = RecommendationFlow(lambda: (state, 22), None, controller, planner)
        with patch.object(planner, "plan_for_modal", return_value=([], None)) as modal:
            flow._run_local_step(state, 22, frozenset({ActionKind.CHOOSE_DISCOVER}))
        modal.assert_called_once()
        choose.assert_not_called()
        controller.execute.assert_not_called()

    def test_response_for_old_log_revision_does_not_click(self):
        feature = self.feature()
        from hslegend.application.recommendation_flow import RecommendationFlow

        controller, choose = Mock(), Mock(return_value=15)
        state = self.state(my_minions=[SimpleNamespace(zone_pos=1, entity_id="25")],
                           oppo_hero=SimpleNamespace(entity_id="702"))
        newer = self.state(log_revision=23)
        flow = RecommendationFlow(lambda: (newer, 23), None, controller,
                                  feature.DeepSeekStrategyPlanner(choose=choose))
        with patch.object(feature, "candidate_actions", return_value=[self.attack()]):
            result = flow._run_local_step(state, 22, None)
        self.assertEqual(result.diagnostics, "revision_changed")
        controller.execute.assert_not_called()
