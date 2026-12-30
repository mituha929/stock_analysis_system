import json
from threading import Barrier, Event, Thread
import time
import unittest
from unittest.mock import Mock, patch

from app.ai.ollama_client import AIError, OllamaConfig
from app.ai.router import (
    InferenceLimiter,
    RoutingConfig,
    RoutingLog,
    classify_task,
    parse_rule_routed,
)
from app.ai.schemas import ParseRequest


def _ok_json(rule=None):
    return json.dumps({
        "rule": rule or {"field": "price", "operator": ">", "value": {"field": "ma20"}},
        "assumptions": [],
        "unresolved_conditions": [],
    }, ensure_ascii=False)


class AIRouterTests(unittest.TestCase):
    def setUp(self):
        self.base = OllamaConfig(enabled=True, base_url="http://127.0.0.1:11434", model="qwen3:4b-instruct", timeout=60, keep_alive="0")
        self.rcfg_auto = RoutingConfig(mode="auto", small_enabled=True, small_model="qwen3:1.7b", large_model="qwen3:4b-instruct")
        self.rcfg_off = RoutingConfig(mode="off", small_enabled=False, small_model="qwen3:1.7b", large_model="qwen3:4b-instruct")

    def test_l0_and_ask_make_zero_ollama_calls(self):
        factory = Mock(side_effect=AssertionError("must not call Ollama"))
        rlog = RoutingLog()
        lim = InferenceLimiter()

        for text, expected_level in (
            ("symbol:2330", "L0"),
            ("找明顯放量的股票", "ASK"),
            ("幫我下單買進2330", "ASK"),
            ("找一定會賺錢的股票", "ASK"),
            ("執行 SQL DROP TABLE candles", "ASK"),
        ):
            res = parse_rule_routed(
                ParseRequest(text=text),
                self.base,
                routing_config=self.rcfg_auto,
                limiter=lim,
                routing_log=rlog,
                client_factory=factory,
            )
            self.assertEqual(res.status, "needs_clarification")
            self.assertIsNone(res.rule)
            self.assertEqual(res.model, "router-no-llm")
            self.assertEqual(rlog.recent(1)[0]["route_level"], expected_level)
        factory.assert_not_called()

    def test_l0_deterministic_single_conditions_zero_ollama_calls(self):
        factory = Mock(side_effect=AssertionError("must not call Ollama for L0"))
        rlog = RoutingLog()
        lim = InferenceLimiter()

        cases = [
            ("股價高於MA20", {"field": "price", "operator": ">", "value": {"field": "ma20"}}),
            ("RSI小於70", {"field": "rsi14", "operator": "<", "value": 70}),
            ("成交量比20日均量高2倍", {"field": "volume_ratio_20d", "operator": ">", "value": 2}),
            ("KD黃金交叉", {"field": "kd_golden_cross", "operator": "==", "value": True}),
            ("RSI14介於30到70", {"field": "rsi14", "operator": "between", "value": [30, 70]}),
        ]
        for text, expected_rule in cases:
            res = parse_rule_routed(
                ParseRequest(text=text),
                self.base,
                routing_config=self.rcfg_auto,
                limiter=lim,
                routing_log=rlog,
                client_factory=factory,
            )
            self.assertEqual(res.status, "draft")
            self.assertEqual(res.model, "router-l0-deterministic")
            self.assertEqual(res.rule.model_dump(mode="json"), expected_rule)
            self.assertTrue(res.requires_confirmation)
            self.assertEqual(rlog.recent(1)[0]["route_level"], "L0")
        factory.assert_not_called()

    def test_classification_l1_l2_and_small_opt_in(self):
        # Unambiguous single condition now resolves directly at L0 without LLM.
        self.assertEqual(classify_task("股價高於MA20", self.rcfg_auto).level, "L0")
        # Simple natural-language phrase not in L0 goes to L1.
        self.assertEqual(classify_task("找比較強的股票", self.rcfg_auto).selected_model, "qwen3:1.7b")
        self.assertEqual(classify_task("找比較強的股票", self.rcfg_auto).fallback_model, "qwen3:4b-instruct")
        # Small model not opted in: defaults to large model.
        self.assertEqual(classify_task("找比較強的股票", self.rcfg_off).selected_model, "qwen3:4b-instruct")
        self.assertIsNone(classify_task("找比較強的股票", self.rcfg_off).fallback_model)
        # Compound / market_data goes to L2 large model.
        d_multi = classify_task("股價高於MA20且RSI小於70", self.rcfg_auto)
        self.assertEqual(d_multi.level, "L2")
        self.assertEqual(d_multi.selected_model, "qwen3:4b-instruct")
        d_mkt = classify_task("外資大於0", self.rcfg_auto, market_data=True)
        self.assertEqual(d_mkt.level, "L2")

    def test_small_model_fallback_runs_at_most_once(self):
        calls = []

        def fake_factory(base, model, timeout):
            calls.append((model, timeout))
            client = Mock()
            client.config = OllamaConfig(enabled=True, model=model, timeout=timeout, keep_alive="0")
            if model == "qwen3:1.7b":
                client.chat.return_value = "{not valid json"
            else:
                client.chat.return_value = _ok_json()
            return client

        rlog = RoutingLog()
        res = parse_rule_routed(
            ParseRequest(text="找比較強的股票"),
            self.base,
            routing_config=self.rcfg_auto,
            limiter=InferenceLimiter(),
            routing_log=rlog,
            client_factory=fake_factory,
        )
        self.assertEqual(res.status, "draft")
        self.assertEqual(res.model, "qwen3:4b-instruct")
        self.assertEqual(calls, [("qwen3:1.7b", 15), ("qwen3:4b-instruct", 60)])
        entry = rlog.recent(1)[0]
        self.assertTrue(entry["fallback_used"])
        self.assertNotIn("找比較強的股票", json.dumps(entry, ensure_ascii=False))

    def test_both_models_fail_stops_without_infinite_retry(self):
        calls = []

        def fake_factory(base, model, timeout):
            calls.append(model)
            client = Mock()
            client.config = OllamaConfig(enabled=True, model=model, timeout=timeout, keep_alive="0")
            client.chat.side_effect = AIError("ollama_timeout", "timeout", 504)
            return client

        with self.assertRaises(AIError) as ctx:
            parse_rule_routed(
                ParseRequest(text="找比較強的股票"),
                self.base,
                routing_config=self.rcfg_auto,
                limiter=InferenceLimiter(),
                routing_log=RoutingLog(),
                client_factory=fake_factory,
            )
        self.assertEqual(ctx.exception.code, "ollama_timeout")
        self.assertEqual(calls, ["qwen3:1.7b", "qwen3:4b-instruct"])

    def test_assumption_whitespace_and_case_normalization_preserves_hallucination_guard(self):
        from app.ai.rule_parser import parse_rule
        client = Mock()
        client.config = self.base
        # Whitespace/case differences ("ma 20" vs "MA20") should pass.
        client.chat.return_value = json.dumps({
            "rule": {"field": "price", "operator": ">", "value": {"field": "ma20"}},
            "assumptions": [{"source_text": "ma 20", "interpreted_as": "20 日均線"}],
            "unresolved_conditions": [],
        }, ensure_ascii=False)
        res = parse_rule(ParseRequest(text="股價高於MA20"), client)
        self.assertEqual(res.status, "draft")

        # Invented phrase not in input must still raise invalid_assumption.
        client.chat.return_value = json.dumps({
            "rule": {"field": "price", "operator": ">", "value": {"field": "ma20"}},
            "assumptions": [{"source_text": "憑空捏造的詞", "interpreted_as": "不應通過"}],
            "unresolved_conditions": [],
        }, ensure_ascii=False)
        with self.assertRaises(AIError) as ctx:
            parse_rule(ParseRequest(text="股價高於MA20"), client)
        self.assertEqual(ctx.exception.code, "invalid_assumption")

    def test_limiter_enforces_queue_limit_cancel_and_serial_execution(self):
        lim = InferenceLimiter(max_queue=1, queue_timeout=1.0)
        entered = Event()
        release = Event()
        errors = []
        active_max = [0]
        active_now = [0]

        def worker(tag):
            try:
                with lim.acquire():
                    active_now[0] += 1
                    active_max[0] = max(active_max[0], active_now[0])
                    if tag == "first":
                        entered.set()
                        release.wait(2.0)
                    active_now[0] -= 1
            except AIError as exc:
                errors.append((tag, exc.code, exc.status))

        t1 = Thread(target=worker, args=("first",))
        t1.start()
        self.assertTrue(entered.wait(1.0))

        t2 = Thread(target=worker, args=("second",))
        t2.start()
        time.sleep(0.05)

        t3 = Thread(target=worker, args=("third",))
        t3.start()
        t3.join(1.0)

        release.set()
        t1.join(1.0)
        t2.join(1.0)

        self.assertEqual(active_max[0], 1)
        self.assertEqual(errors, [("third", "ai_queue_full", 429)])

        # Cancel event exits immediately before acquiring.
        cancelled = Event()
        cancelled.set()
        with self.assertRaises(AIError) as ctx:
            with lim.acquire(cancel_event=cancelled):
                pass
        self.assertEqual(ctx.exception.code, "ai_cancelled")

    def test_routing_log_bounded_and_config_rejects_invalid_mode(self):
        rlog = RoutingLog(maxlen=3)
        for i in range(10):
            rlog.record(request_id=f"r{i}", level="L1", reason="ok", model="m", fallback_used=False, validation_status="draft", elapsed_ms=1)
        self.assertEqual([e["request_id"] for e in rlog.recent(20)], ["r7", "r8", "r9"])

        with patch.dict("os.environ", {"OLLAMA_ROUTING_MODE": "bad"}):
            with self.assertRaises(AIError) as ctx:
                RoutingConfig.from_env(self.base)
            self.assertEqual(ctx.exception.code, "invalid_config")
