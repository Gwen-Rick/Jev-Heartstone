import unittest
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

from desktop_pet import DecisionFeed, DesktopPet
from pet_speech import SpeechStack, speech_position, stack_positions
import web_ui


class DesktopPetTests(unittest.TestCase):
    def test_global_quit_hotkey_starts_one_background_shutdown_and_unregisters(self):
        import desktop_pet

        pet = DesktopPet.__new__(DesktopPet)
        pet.root = Mock()
        pet.hwnd = 123
        pet.menu_requested = Mock()
        pet.exit_requested = Event()
        pet.backend = Mock()
        callbacks = {}

        def register(key, callback):
            callbacks[key] = callback
            return key

        def press_twice():
            callbacks["ctrl+alt+q"]()
            callbacks["ctrl+alt+q"]()

        pet.root.mainloop.side_effect = press_twice
        with (
            patch.object(desktop_pet.keyboard, "add_hotkey", side_effect=register),
            patch.object(desktop_pet.keyboard, "remove_hotkey") as remove,
            patch.object(desktop_pet, "Thread") as worker,
        ):
            pet.run()
        worker.assert_called_once_with(target=pet.backend.shutdown_desktop_pet,
                                       name="hs-pet-quit", daemon=True)
        worker.return_value.start.assert_called_once()
        self.assertEqual(remove.call_args_list, [call("ctrl+alt+q"), call("ctrl+alt+d")])
        pet.root.destroy.assert_called_once()

    def test_pet_only_speaks_new_model_decisions_during_play(self):
        feed = DecisionFeed(4)
        self.assertEqual(feed.read([
            {"seq": 4, "msg": "[SYS] DeepSeek #2 上一局的建议"},
            {"seq": 5, "msg": "[SYS] 单一候选：结束回合"},
            {"seq": 6, "msg": "[WARN] DeepSeek 请求失败"},
        ], 6, running=True), [])
        self.assertEqual(feed.read([
            {"seq": 7, "msg": "[SYS] DeepSeek #3 打出 1 号手牌"},
            {"seq": 8, "msg": "[SYS] DeepSeek #4 攻击敌方英雄"},
        ], 8, running=True), ["打出 1 号手牌", "攻击敌方英雄"])
        self.assertEqual(feed.read([
            {"seq": 9, "msg": "[SYS] DeepSeek #5 结束回合"},
        ], 9, running=False), [])
        self.assertEqual(feed.read([], 9, running=True), [])

    def test_deepseek_mulligan_and_discover_appear_as_speech(self):
        feed = DecisionFeed(0)
        self.assertEqual(feed.read([
            {"seq": 1, "msg": "[SYS] DeepSeek 换牌 换掉第 2、3 张牌"},
            {"seq": 2, "msg": "[SYS] 本地换牌：保留全部"},
            {"seq": 3, "msg": "[SYS] DeepSeek 发现 选择第2张「血帆袭击者」"},
            {"seq": 4, "msg": "[SYS] DeepSeek 发现选牌服务不可用（超时），采用本地选牌。"},
        ], 4, running=True), ["换掉第 2、3 张牌", "选择第2张「血帆袭击者」"])

    def test_new_speech_retires_older_messages_and_caps_the_stack(self):
        stack = SpeechStack()
        stack.add(["甲", "乙", "丙", "丁"], now=10)
        frames = stack.frames(10.25)
        self.assertEqual([line.text for line, _, _ in frames], ["乙", "丙", "丁"])
        self.assertEqual(frames[-1][1:], (1.0, 0))
        faded = stack.frames(10.9)
        self.assertGreater(faded[0][2], frames[0][2])
        self.assertLess(faded[0][1], frames[0][1])
        self.assertEqual([line.text for line, _, _ in stack.frames(11.5)], ["丁"])

    def test_speech_waits_then_fades_without_a_new_decision(self):
        stack = SpeechStack()
        stack.add(["结束回合"], now=4)
        self.assertEqual(stack.frames(10)[0][1:], (1.0, 0))
        alpha, rise = stack.frames(10.8)[0][1:]
        self.assertTrue(0 < alpha < 1)
        self.assertGreater(rise, 0)
        self.assertEqual(stack.frames(11.5), [])

    def test_full_stack_fades_the_oldest_before_showing_the_next_message(self):
        stack = SpeechStack()
        stack.add(["甲", "乙", "丙"], now=10)
        old_opacity = stack.frames(10.3)[0][1]
        stack.add(["丁"], now=10.3)
        self.assertEqual(stack.frames(10.3)[0][0].text, "甲")
        self.assertAlmostEqual(stack.frames(10.3)[0][1], old_opacity)
        self.assertLess(stack.frames(10.4)[0][1], old_opacity)
        self.assertEqual([line.text for line, _, _ in stack.frames(10.51)], ["乙", "丙", "丁"])

    def test_stacked_bubbles_fit_above_latest_with_different_heights(self):
        work = (0, 0, 1280, 720)
        pet = (1070, 0, 1256, 248)
        sizes = [(142, 50), (210, 86), (154, 53)]
        positions, on_left = stack_positions(pet, work, sizes)
        self.assertTrue(on_left)
        self.assertGreaterEqual(positions[0][1], work[1])
        self.assertLessEqual(positions[-1][1] + sizes[-1][1], work[3])
        self.assertEqual(len({x + width for (x, _), (width, _) in zip(positions, sizes)}), 1)
        for (_, y), (_, height), (_, next_y) in zip(positions, sizes, positions[1:]):
            self.assertLess(y + height, next_y)

    def test_speech_follows_pet_within_monitor_work_area(self):
        work_area = (-1920, 0, 0, 1040)
        self.assertEqual(speech_position((-1850, 900, -1680, 1120), work_area, (250, 110)),
                         (-1672, 930, False))
        self.assertEqual(speech_position((-180, 50, -10, 270), work_area, (250, 110)),
                         (-438, 98, True))

    def test_native_prepare_keeps_only_the_pet_open(self):
        with patch.object(web_ui, "_DESKTOP_PET", True), \
             patch.object(web_ui, "CTRL", web_ui._Controller()), \
             patch.object(web_ui, "_bind_overlay") as overlay, \
             patch.object(web_ui, "_log"), \
             patch.object(web_ui.threading, "Thread") as thread:
            result = web_ui.api_prepare()
        self.assertTrue(result["ok"])
        self.assertTrue(result["preparing"])
        overlay.assert_not_called()
        thread.assert_called_once_with(target=web_ui._prepare_desktop,
                                       name="hs-prepare", daemon=True)
        thread.return_value.start.assert_called_once()

    def test_native_prepare_failure_keeps_start_disabled(self):
        with (
            patch.object(web_ui, "CTRL", web_ui._Controller()),
            patch.object(web_ui, "_bring_hearthstone_foreground", return_value=False),
            patch.object(web_ui, "_log"),
        ):
            web_ui.CTRL.preparing = True
            web_ui._prepare_desktop()
            status = web_ui.desktop_pet_status()
        self.assertFalse(status["prepared"])
        self.assertFalse(status["preparing"])
        self.assertIn("炉石", status["last_error"])

    def test_start_requires_configured_deepseek_key_before_scheduling_worker(self):
        from hslegend.adapters.legacy import deepseek_planner

        controller = web_ui._Controller()
        with (
            patch.object(web_ui, "CTRL", controller),
            patch.object(web_ui, "load_config", return_value={"name": "Tester#1234", "log_root": "."}),
            patch.object(deepseek_planner, "has_api_key", return_value=False),
            patch.object(web_ui, "_resident_set_arm_pending") as arm,
            patch.object(web_ui, "_resident_note_automation_started") as note,
            patch.object(web_ui, "_persist_schedule") as schedule,
            patch.object(web_ui, "_log"),
            patch.object(web_ui.threading, "Thread") as worker,
        ):
            result = web_ui.api_start({})
        self.assertFalse(result["ok"])
        self.assertIn("DeepSeek", result["error"])
        self.assertFalse(controller.starting)
        for action in (arm, note, schedule, worker):
            action.assert_not_called()

    def test_settings_masks_key_and_saves_it_separately_from_log_settings(self):
        import desktop_pet

        pet = DesktopPet.__new__(DesktopPet)
        pet.settings = None
        pet.root = Mock()
        pet.backend = Mock()
        pet.backend.load_config.return_value = {"name": "Tester#1234", "log_root": "."}
        pet.backend.desktop_pet_api_key_source.return_value = "windows"
        pet.backend.desktop_pet_save_api_key.return_value = {"ok": True, "source": "windows"}
        variables = []

        def string_var(_parent, value=""):
            var = Mock()
            var.get.return_value = value
            variables.append(var)
            return var

        with (
            patch.object(desktop_pet, "tk", SimpleNamespace(Toplevel=Mock(), StringVar=string_var)),
            patch.object(desktop_pet, "ttk", Mock()) as widgets,
        ):
            pet._open_settings()
            masked = [call.kwargs["textvariable"] for call in widgets.Entry.call_args_list
                      if call.kwargs.get("show")]
            self.assertEqual(len(masked), 1)
            password = masked[0]
            self.assertEqual(password.get(), "")
            password.get.return_value = "sk-test-only"
            button = next(call for call in widgets.Button.call_args_list
                          if call.kwargs.get("text") == "保存密钥")
            button.kwargs["command"]()
        pet.backend.desktop_pet_save_api_key.assert_called_once_with("sk-test-only")
        pet.backend.api_save_config.assert_not_called()
        password.set.assert_called_with("")
        self.assertIn("已保存", variables[-1].set.call_args.args[0])


if __name__ == "__main__":
    unittest.main()
