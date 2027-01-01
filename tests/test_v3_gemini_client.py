"""Transport checks for V3's Gemini structured preview."""
import json
import unittest
from urllib.error import HTTPError
from unittest.mock import patch

from app.ai.gemini_client import GeminiClient, GeminiConfig
from app.ai.ollama_client import AIError


class GeminiTransportTests(unittest.TestCase):
    def setUp(self):
        self.config = GeminiConfig("gemini-3.5-flash-lite", "fixture-key")
        self.client = GeminiClient(self.config)
        self.messages = [
            {"role": "system", "content": "rules"},
            {"role": "assistant", "content": "example"},
            {"role": "user", "content": "股價高於MA20"},
        ]
        self.opener = self.enterContext(patch("app.ai.gemini_client.build_opener")).return_value

    def test_uses_bounded_schema_and_keeps_key_in_header(self):
        model_json = '{"rule":null,"assumptions":[],"unresolved_conditions":["請補充"]}'
        response = {"candidates": [{"finishReason": "STOP", "content": {
            "parts": [{"thought": True, "text": "ignored"}, {"text": model_json}]
        }}]}
        self.opener.open.return_value.__enter__.return_value.read.return_value = json.dumps(response).encode()
        self.assertEqual(self.client.chat(self.messages, {}, num_predict=700), model_json)
        request = self.opener.open.call_args.args[0]
        self.assertTrue(request.full_url.startswith("https://generativelanguage.googleapis.com/"))
        self.assertNotIn("fixture-key", request.full_url)
        self.assertNotIn("fixture-key", repr(self.config))
        self.assertNotIn(b"fixture-key", request.data)
        self.assertEqual(request.get_header("X-goog-api-key"), "fixture-key")
        body = json.loads(request.data)
        self.assertEqual([part["role"] for part in body["contents"]], ["model", "user"])
        self.assertIn("Group2", body["generationConfig"]["responseJsonSchema"]["$defs"])

    def test_provider_errors_do_not_expose_body_and_incomplete_output_is_rejected(self):
        self.opener.open.side_effect = HTTPError("https://example.invalid", 429, "fixture-key", {}, None)
        with self.assertRaises(AIError) as caught:
            self.client.chat(self.messages, {})
        self.assertEqual(caught.exception.code, "gemini_rate_limited")
        self.assertNotIn("fixture-key", str(caught.exception))

        self.opener.open.side_effect = None
        self.opener.open.return_value.__enter__.return_value.read.return_value = (
            b'{"candidates":[{"finishReason":"MAX_TOKENS"}]}'
        )
        with self.assertRaises(AIError) as caught:
            self.client.chat(self.messages, {})
        self.assertEqual(caught.exception.code, "gemini_invalid_response")
