import unittest
from src import emotes


class EmoteTests(unittest.TestCase):
    def setUp(self):
        self.flow = emotes.EmoteSession()
        self.flow.reset(saw_mulligan=True)
        self.sent = []
        self.cfg = dict(emotes.DEFAULT_SETTINGS, opening_enabled=True, reply_enabled=True)

    def step(self, now=0, text='', ready=True, safe=True, turn=1):
        return self.flow.step(now=now, turn=turn, ready=ready, safe=safe,
                              settings=self.cfg, read_bubble=lambda: text,
                              send=lambda kind: self.sent.append(kind))

    def test_opening_waits_for_ready_then_sends_once(self):
        self.assertTrue(self.step(ready=False))
        self.assertEqual(self.sent, [])
        self.assertTrue(self.step(now=7, ready=False))
        self.assertEqual(self.sent, [])
        self.step(now=8)
        self.step(now=9)
        self.assertEqual(self.sent, ['greetings'])

    def test_opening_waits_seven_seconds_from_first_battle_tick(self):
        self.assertFalse(self.step(now=20, turn=0))
        self.assertIsNone(self.flow.opening_since)
        self.assertTrue(self.step(now=30))
        self.assertTrue(self.step(now=36.99))
        self.assertEqual(self.sent, [])
        self.assertTrue(self.step(now=37))
        self.assertEqual(self.sent, ['greetings'])
        self.assertFalse(self.step(now=38))
        self.assertEqual(self.sent, ['greetings'])

    def test_midgame_resume_does_not_send_opening(self):
        self.flow.reset(saw_mulligan=False)
        self.step()
        self.assertEqual(self.sent, [])

    def test_next_game_can_send_again(self):
        self.step()
        self.step(now=7)
        self.flow.reset(saw_mulligan=True)
        self.step(now=10)
        self.assertEqual(self.sent, ['greetings'])
        self.step(now=17)
        self.assertEqual(self.sent, ['greetings', 'greetings'])

    def test_same_bubble_text_jitter_and_unknown_frame_do_not_repeat(self):
        self.cfg['opening_enabled'] = False
        for t, text in [(0,'打得不错'), (1,'打得不错'), (8,None), (9,'打得不锗'), (10,'打得不错')]:
            self.step(now=t, text=text)
        self.assertEqual(self.sent, ['greetings'])

    def test_bubble_must_disappear_before_same_text_can_reply_again(self):
        self.cfg['opening_enabled'] = False
        for t, text in [(0,'你好'),(1,'你好'),(6,''),(7,''),(8,'你好'),(9,'你好')]:
            self.step(now=t, text=text)
        self.assertEqual(self.sent, ['greetings','greetings'])

    def test_busy_defers_reply_until_safe(self):
        self.cfg['opening_enabled'] = False
        self.step(text='你好', safe=False)
        self.step(now=1, text='你好', safe=False)
        self.assertEqual(self.sent, [])
        self.step(now=2, text='你好')
        self.assertEqual(self.sent, ['greetings'])

    def test_expired_reply_not_sent_after_long_choice(self):
        self.cfg['opening_enabled'] = False
        self.step(text='你好', safe=False)
        self.step(now=1, text='你好', safe=False)
        self.step(now=8, text='你好')
        self.assertEqual(self.sent, [])

    def test_disabled_never_reads_screen(self):
        self.flow.step(now=0,turn=1,ready=True,safe=True,
            settings=emotes.DEFAULT_SETTINGS,
            read_bubble=lambda: self.fail('disabled read'),send=lambda x:self.fail('disabled send'))

    def test_invalid_settings_rejected(self):
        for change in ({'opening_enabled':'false'}, {'reply_kind':'bad'}, {'reply_enabled':1}):
            with self.assertRaises(ValueError):
                emotes.normalize_settings(change, strict=True)

    def test_gesture_sequence_and_stop_during_wait(self):
        calls=[]
        emotes.perform_emote('threaten', right=lambda *p:calls.append(('right',p)),
            left=lambda *p:calls.append(('left',p)), wait=lambda s:calls.append(('wait',s)),
            stopped=lambda:False)
        self.assertEqual(calls, [('right',(960,850)),('wait',0.5),('left',(1160,860))])
        calls=[]
        emotes.perform_emote('greetings', right=lambda *p:calls.append('right'),
            left=lambda *p:calls.append('left'),wait=lambda s:calls.append('wait'),
            stopped=lambda:len(calls)>1)
        self.assertEqual(calls,['right','wait'])


if __name__ == '__main__':
    unittest.main()
