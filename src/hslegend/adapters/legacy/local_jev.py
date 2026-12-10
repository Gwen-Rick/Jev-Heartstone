"""LLM-as-Jev suffix scoring with a local llama.cpp server."""

from collections import defaultdict
import json
import math
from time import monotonic

import requests


SERVER_URL = "http://127.0.0.1:8766"
ANSWER_PREFIX = "Best answer: ["
DECISION_TIMEOUT = 18.0


class LocalJevError(RuntimeError):
    """The local server could not score every legal option."""


def _local_session():
    session = requests.Session()
    session.trust_env = False
    return session


def server_ready():
    try:
        with _local_session() as session:
            response = session.get(SERVER_URL + "/health", timeout=0.6, allow_redirects=False)
            return response.status_code == 200 and response.json().get("status") == "ok"
    except (requests.RequestException, ValueError, AttributeError):
        return False


def _json(data):
    return json.dumps(data, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")


class LocalJevClient:
    def __init__(self, instructions, *, post=None, stopped=None):
        self._instructions = instructions
        self._session = _local_session() if post is None else None
        self._post = post
        self._stopped = stopped

    def _request(self, route, body, deadline):
        remaining = deadline - monotonic()
        if remaining <= 0 or (self._stopped and self._stopped()):
            raise LocalJevError("本地 Jev 决策已超时或停止")
        if self._post is not None:
            return self._post(route, body)
        response = self._session.post(
            SERVER_URL + route, json=body, timeout=(min(0.8, remaining), remaining),
            allow_redirects=False,
        )
        response.raise_for_status()
        return response.json()

    def _tokens(self, content, deadline):
        reply = self._request("/tokenize", {
            "content": content, "add_special": False, "parse_special": True,
        }, deadline)
        return tuple(reply["tokens"])

    def _completion(self, request, deadline):
        reply = self._request("/completion", request, deadline)
        if reply.get("truncated"):
            raise LocalJevError("当前局面和候选超过本地模型的上下文容量")
        return reply["completion_probabilities"][0]

    def _next_tokens(self, prefix, targets, deadline):
        request = {
            "prompt": list(prefix), "n_predict": 1, "n_probs": 64,
            "temperature": 0, "cache_prompt": True, "post_sampling_probs": False,
            "backend_sampling": False, "ignore_eos": True,
        }
        reply = self._completion(request, deadline)
        scores = {row["id"]: row["logprob"] for row in reply["top_logprobs"]}
        if "id" in reply:
            scores.setdefault(reply["id"], reply["logprob"])

        # When a legal token falls outside the returned top list, force its
        # sampling and read the unmodified, pre-sampling log probability.
        for token in sorted(targets - scores.keys()):
            forced = self._completion(request | {
                "n_probs": 1, "logit_bias": [[token, 100]],
            }, deadline)
            if forced["id"] != token:
                raise LocalJevError("本地模型未返回指定候选 token 的概率")
            scores[token] = forced["logprob"]
        result = {token: float(scores[token]) for token in targets}
        if any(not math.isfinite(score) or score > 0 for score in result.values()):
            raise LocalJevError("本地模型返回了无效的候选概率")
        return result

    def probabilities(self, decision):
        """Return probabilities keyed by the game's existing action IDs."""
        deadline = monotonic() + DECISION_TIMEOUT
        try:
            options = decision["options"]
            ids = [option["id"] for option in options]
            if not ids or any(type(identifier) is not int for identifier in ids) or len(set(ids)) != len(ids):
                raise LocalJevError("候选动作编号无效")
            state = {key: value for key, value in decision.items() if key != "options"}
            numbered = [f"[{index}] " + _json({key: value for key, value in option.items() if key != "id"})
                        for index, option in enumerate(options, 1)]
            message = "State: " + _json(state) + "\nOptions:\n" + "\n".join(numbered)
            prompt = self._request("/apply-template", {
                "messages": [
                    {"role": "system", "content": self._instructions + "只选择一个最优选项。"},
                    {"role": "user", "content": message},
                ],
                "chat_template_kwargs": {"enable_thinking": False},
                "add_generation_prompt": True,
            }, deadline)["prompt"] + ANSWER_PREFIX
            prefix = self._tokens(prompt, deadline)

            suffixes = []
            edges = defaultdict(set)
            for index in range(1, len(ids) + 1):
                full = self._tokens(prompt + f"{index}]", deadline)
                suffix = full[len(prefix):]
                if full[:len(prefix)] != prefix or not suffix:
                    raise LocalJevError("当前模型的候选编号无法共享同一分词前缀")
                suffixes.append(suffix)
                for depth, token in enumerate(suffix):
                    edges[suffix[:depth]].add(token)

            scores = {ctx: self._next_tokens(prefix + ctx, edges[ctx], deadline)
                      for ctx in sorted(edges)}
            totals = [sum(scores[suffix[:depth]][token] for depth, token in enumerate(suffix))
                      for suffix in suffixes]
            maximum = max(totals)
            weights = [math.exp(total - maximum) for total in totals]
            normalizer = sum(weights)
            return {identifier: weight / normalizer for identifier, weight in zip(ids, weights)}
        except requests.Timeout as exc:
            raise LocalJevError("本地 Jev 请求超时") from exc
        except requests.RequestException as exc:
            raise LocalJevError("无法连接本地 Jev 服务，请检查模型服务是否在运行") from exc
        except (KeyError, IndexError, TypeError, ValueError) as exc:
            raise LocalJevError("本地模型返回的候选评分格式无效") from exc
