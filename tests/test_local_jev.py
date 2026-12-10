import math
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import _srcpath  # noqa: F401
from hslegend.adapters.legacy import deepseek_planner


class LocalJevTests(unittest.TestCase):
    def server(self, payload, *, hide=()):
        from hslegend.adapters.legacy.local_jev import LocalJevClient

        calls = []

        def reply(path, body):
            calls.append((path, body))
            if path == "/apply-template":
                return {"prompt": "assistant\n"}
            if path == "/tokenize":
                return {"tokens": list(map(ord, body["content"]))}
            ending = "".join(map(chr, body["prompt"])).split("Best answer: [")[1]
            distribution = payload.get(ending, {"]": 0.9})
            entries = [{"id": ord(token), "logprob": math.log(probability)}
                       for token, probability in distribution.items()]
            if "logit_bias" in body:
                wanted = body["logit_bias"][0][0]
                forced = next(row for row in entries if row["id"] == wanted)
                return {"completion_probabilities": [forced | {"top_logprobs": []}]}
            return {"completion_probabilities": [{
                "top_logprobs": [row for row in entries if chr(row["id"]) not in hide],
            }]}

        return LocalJevClient("选最有利的动作。", post=reply), calls

    def test_scores_and_compares_complete_numbered_suffixes(self):
        options = [{"id": index * 17, "action": f"动作 {index}"} for index in range(1, 11)]
        root = {str(index): 0.025 for index in range(2, 10)} | {"1": 0.5}
        client, calls = self.server({"": root, "1": {"]": 0.05, "0": 0.85}})

        scores = client.probabilities({"state": {"mana": 2}, "options": options})

        self.assertAlmostEqual(sum(scores.values()), 1.0)
        self.assertAlmostEqual(scores[170], 0.3825 / 0.5875)
        self.assertGreater(scores[170], scores[17])
        self.assertEqual(set(scores), {option["id"] for option in options})
        completion_requests = [body for path, body in calls if path == "/completion"]
        self.assertEqual(sum("".join(map(chr, body["prompt"])).endswith("[")
                             for body in completion_requests), 1)

    def test_scores_a_legal_token_omitted_from_the_server_top_list(self):
        client, calls = self.server({"": {"1": 0.44, "2": 0.55}}, hide=("2",))

        scores = client.probabilities({"state": {}, "options": [{"id": 90}, {"id": 15}]})

        self.assertAlmostEqual(scores[15], 5 / 9)
        self.assertTrue(any(body.get("logit_bias") == [[ord("2"), 100]] for _, body in calls))

    def test_mulligan_uses_the_local_model_and_maps_the_selected_mask(self):
        state = SimpleNamespace(
            is_end=False, game_num_turns_in_play=0,
            my_hand_cards=[SimpleNamespace(card_id=card_id)
                           for card_id in ("EX1_001", "EX1_002", "EX1_003")],
        )
        with patch.dict("os.environ", {"HS_DECISION_BACKEND": "local_jev"}), \
                patch("hslegend.adapters.legacy.local_jev.LocalJevClient.probabilities",
                      return_value={0: 0.2, 5: 0.8}) as local, \
                patch.object(deepseek_planner.DeepSeekClient, "choose",
                             side_effect=AssertionError("cloud must not be called")):
            selected = deepseek_planner.DeepSeekMulliganPlanner().choose(state)

        self.assertEqual(selected, (0, 2))
        self.assertEqual(local.call_args.args[0]["options"][5], {"id": 5, "replace_slots": [1, 3]})

    def test_local_action_appears_in_the_desktop_pet_bubble(self):
        from desktop_pet import DecisionFeed

        feed = DecisionFeed(0)
        self.assertEqual(feed.read([
            {"seq": 1, "msg": "[SYS] 本地 Jev #23 我方随从攻击敌方英雄"},
        ], 1, running=True), ["我方随从攻击敌方英雄"])

    def test_local_mode_without_a_cloud_key(self):
        probe = Mock(return_value=True)
        with patch.dict("os.environ", {"HS_DECISION_BACKEND": "local_jev"}), \
                patch.object(deepseek_planner, "has_api_key", return_value=False), \
                patch("hslegend.adapters.legacy.local_jev.server_ready", probe):
            self.assertIsNone(deepseek_planner.decision_start_error())

    def test_closed_local_service_does_not_fall_back_to_cloud(self):
        with patch.dict("os.environ", {"HS_DECISION_BACKEND": "local_jev"}), \
                patch.object(deepseek_planner, "has_api_key", return_value=True), \
                patch("hslegend.adapters.legacy.local_jev.server_ready", return_value=False):
            self.assertIn("本地", deepseek_planner.decision_start_error())
