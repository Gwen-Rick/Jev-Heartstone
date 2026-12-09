"""Execute real boundary functions with desktop I/O replaced, without booting FSM."""
import ast
import json
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import config
from src.emotes import EmoteSession, DEFAULT_SETTINGS, bubble_crop

ROOT = Path(__file__).resolve().parents[1]


def load_functions(file, names, namespace):
    tree = ast.parse((ROOT / file).read_text(encoding='utf-8-sig'))
    functions = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in names]
    assert len(functions) == len(names)
    exec(compile(ast.Module(body=functions, type_ignores=[]), file, 'exec'), namespace)
    return namespace


class IntegrationTests(unittest.TestCase):
    def test_new_match_clears_previous_target_guard(self):
        controller=SimpleNamespace(emote_blocked_turn=1)
        ns=load_functions('FSM_action.py',['reset_game_session'], {
            'initialize_recommendation_automation':lambda:None,
            'log_state':SimpleNamespace(game_generation=2,game_num_turns_in_play=0),
            '_emote_session':EmoteSession(), 'manual_controller':controller,
            'surrender_rules':SimpleNamespace(engine=SimpleNamespace(reset=lambda:None)),
            'recommendation_reader':None,'mulligan_reader':None,
            'click':SimpleNamespace(center_mouse=lambda:None)})
        ns['reset_game_session']()
        self.assertIsNone(controller.emote_blocked_turn)
        self.assertTrue(ns['_emote_session'].opening_pending)

    def test_send_rechecks_state_after_menu_delay(self):
        from contextlib import nullcontext
        from src.emotes import perform_emote, EMOTES
        calls=[]
        snapshot=SimpleNamespace(is_end=False,game_num_turns_in_play=1)
        stopped=threading.Event()
        def wait(seconds):
            calls.append('wait')
            snapshot.is_end=True
        ns=load_functions('FSM_action.py',['_send_emote'], {
            'get_screen':SimpleNamespace(get_HS_hwnd=lambda:1),
            'click':SimpleNamespace(action_cancellation=lambda event:nullcontext(),
                hearthstone_action_session=nullcontext, _wait_delay=wait,
                right_click=lambda *p:calls.append('right'),left_click=lambda *p:calls.append('left'),
                win32gui=SimpleNamespace(GetForegroundWindow=lambda:1)),
            'shutdown_event':stopped,'refresh_snapshot':lambda:snapshot,
            'log_state':SimpleNamespace(game_generation=4),
            '_choice_panel_open':lambda:False,'perform_emote':perform_emote,
            'recommendation_flow':None,'manual_controller':SimpleNamespace(),
            'EMOTES':EMOTES,'info_print':lambda text:None})
        ns['_send_emote']('greetings',4,1)
        self.assertEqual(calls,['right','wait'])

    def test_targetless_choice_blocks_emotes_until_next_successful_action(self):
        # Exercise the actual controller wrapper without constructing a mouse.
        import _srcpath
        from hslegend.adapters.legacy.actions import (DiscoverChoiceAction,
            UseAbilityAction, ActionCancelled, ActionExecutionResult, EndTurnAction)
        tree=ast.parse((ROOT/'manual_controller.py').read_text(encoding='utf8'))
        cls=next(n for n in tree.body if isinstance(n,ast.ClassDef) and n.name=='ManualController')
        method=next(n for n in cls.body if isinstance(n,ast.FunctionDef) and n.name=='execute')
        method.returns=None
        for arg in method.args.args: arg.annotation=None
        ns=dict(DiscoverChoiceAction=DiscoverChoiceAction,UseAbilityAction=UseAbilityAction,
                ActionCancelled=ActionCancelled,ActionExecutionResult=ActionExecutionResult)
        exec(compile(ast.Module(body=[method],type_ignores=[]),'manual_controller.py','exec'),ns)
        controller=SimpleNamespace(_execute=lambda a,s:ActionExecutionResult(True,'ok'),output=lambda x:None)
        state=SimpleNamespace(game_num_turns_in_play=3)
        ns['execute'](controller,DiscoverChoiceAction(0,3),state)
        self.assertEqual(getattr(controller,'emote_blocked_turn',None),3)
        ns['execute'](controller,EndTurnAction(),state)
        self.assertIsNone(controller.emote_blocked_turn)

    def test_save_read_and_calibration_roundtrip_preserves_unrelated_settings(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'ui_config.json'
            path.write_text(json.dumps({'name':'测试玩家#1234', 'roi_frame':'client',
                'opponent_emote_roi':[580,230,880,435]}), encoding='utf8')
            ctrl = SimpleNamespace(lock=threading.Lock(), automation_thread=None)
            ns = load_functions('web_ui.py', ['_current_emotes','api_save_emotes'], {
                'CTRL':ctrl, 'CONFIG_PATH':path, 'json':json,
                'load_config':lambda:json.loads(path.read_text(encoding='utf8')), '_log':lambda *a:None})
            result = ns['api_save_emotes']({'opening_enabled':True,'opening_kind':'threaten'})
            self.assertTrue(result['ok'])
            self.assertEqual(json.loads(path.read_text(encoding='utf8'))['name'], '测试玩家#1234')
            with patch.object(config, 'CONFIG_PATH', path), patch.object(config, 'ROOT', Path(folder)):
                self.assertEqual(config.emote_settings()['opening_kind'], 'threaten')
                cfg = config.RecommendationConfig()
                self.assertEqual(cfg.opponent_emote_roi,(580,230,880,435))
                from screen_regions import calibration_target
                self.assertEqual(calibration_target(cfg, 'opponent_emote')['box'], (580,230,880,435))
            old = path.read_bytes()
            self.assertFalse(ns['api_save_emotes']({'reply_kind':'unknown'})['ok'])
            ctrl.automation_thread = object()
            self.assertFalse(ns['api_save_emotes']({'reply_enabled':True})['ok'])
            self.assertEqual(path.read_bytes(), old)

    def test_opening_hook_runs_on_opponent_turn_before_normal_turn_branch(self):
        calls=[]
        ns=load_functions('FSM_action.py',['run_automatic_battle_step'], {
            'refresh_snapshot':lambda:SimpleNamespace(is_end=False,is_my_turn=False),
            '_concede_triggered':False, '_maybe_surrender_by_rules':lambda:None,
            '_run_emote_step':lambda snapshot:calls.append('emote') or True,
            '_human_like_opponent_minions':lambda s:self.fail('continued after emote')})
        ns['run_automatic_battle_step']()
        self.assertEqual(calls,['emote'])

    def test_opening_timeout_does_not_block_play_forever(self):
        flow=EmoteSession(); flow.reset(saw_mulligan=True)
        args=dict(turn=1,ready=False,safe=True,
            settings=dict(DEFAULT_SETTINGS,opening_enabled=True),
            read_bubble=lambda:'',send=lambda k:self.fail('not ready'))
        self.assertTrue(flow.step(now=0,**args))
        self.assertFalse(flow.step(now=12,**args))

    def test_cream_bubble_passes_but_dark_or_gold_board_does_not(self):
        import numpy as np
        import cv2
        board=np.full((195,285,3),(70,130,180),dtype=np.uint8)
        self.assertIsNone(bubble_crop(board))
        cv2.rectangle(board,(25,40),(260,175),(225,232,234),-1)
        cv2.putText(board,'Hello',(65,110),cv2.FONT_HERSHEY_SIMPLEX,1,(15,15,15),2)
        self.assertIsNotNone(bubble_crop(board))

    def test_ocr_failure_does_not_rearm_bubble(self):
        flow=EmoteSession(); sent=[]
        args=dict(turn=1,ready=True,safe=True,settings=dict(DEFAULT_SETTINGS,reply_enabled=True),send=sent.append)
        for now,text in [(0,'Hello'),(1,'Hello'),(6,None),(7,None),(8,'Hello')]:
            flow.step(now=now,read_bubble=lambda t=text:t,**args)
        self.assertEqual(sent,['greetings'])


if __name__ == '__main__':
    unittest.main()
