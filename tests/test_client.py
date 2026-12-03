from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("OPENPROMPTENHANCER_NO_PREFETCH", "1")

# Make the package importable both from F:\ComfyKaggle (the development
# workspace) and from a checkout whose root folder is the package itself.
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from OpenPromptEnhancer.client import (  # noqa: E402
    ApiError,
    chat_completion,
    fetch_models_cached,
)
from OpenPromptEnhancer.config import get_active_provider, load_config  # noqa: E402

from .mock_server import MockOpenAIServer  # noqa: E402


class ClientTests(unittest.TestCase):
    def setUp(self):
        self.server = MockOpenAIServer().start()
        self.addCleanup(self.server.stop)

        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.dir = Path(self.temp.name)
        self.config_file = self.dir / "config.json"

        self.config_data = {
            "active": "mock",
            "fetch_models_on_startup": False,
            "providers": {
                "mock": {
                    "label": "Mock",
                    "base_url": f"{self.server.base_url}/v1",
                    "models_url": self.server.models_url,
                    "api_key": "test-key",
                    "timeout_seconds": 10,
                    "models_timeout_seconds": 5,
                    "models": [],
                }
            },
        }
        self.config_file.write_text(json.dumps(self.config_data), encoding="utf-8")
        config = load_config(self.config_file)
        self.name, self.provider = get_active_provider(config)
        self.state = self.server.state

    def fetch(self, force=True, provider=None):
        return fetch_models_cached(
            self.name,
            provider or self.provider,
            config_path_override=self.config_file,
            force=force,
        )

    def chat(self, provider=None, **overrides):
        kwargs = {
            "provider_name": self.name,
            "provider": provider or self.provider,
            "model": "test-chat",
            "system_prompt": "Rewrite the prompt.",
            "prompt": "a cat",
            "temperature": 0.3,
            "max_tokens": 64,
            "config_path_override": self.config_file,
        }
        kwargs.update(overrides)
        return asyncio.run(chat_completion(**kwargs))

    def posts(self):
        return [request for request in self.state.requests if request["method"] == "POST"]

    def header(self, request, name):
        for key, value in request["headers"].items():
            if key.lower() == name.lower():
                return value
        return None

    def test_fetch_models_filters_non_chat_models(self):
        models = self.fetch()
        self.assertEqual([model["id"] for model in models], ["test-chat"])
        self.assertTrue((self.dir / "models_cache.json").exists())

    def test_fetch_models_sends_auth_and_uses_cache(self):
        self.state.models_require_auth = True
        self.fetch(force=True)
        requests = [request for request in self.state.requests if request["method"] == "GET"]
        self.assertEqual(len(requests), 1)
        self.assertEqual(self.header(requests[0], "Authorization"), "Bearer test-key")

        self.fetch(force=False)
        requests = [request for request in self.state.requests if request["method"] == "GET"]
        self.assertEqual(len(requests), 1, "fresh cache should avoid a second GET")

    def test_fetch_models_401_raises_without_fallback(self):
        self.state.models_status = 401
        self.state.models_error = "invalid key"
        with self.assertRaises(ApiError) as raised:
            self.fetch(force=True)
        self.assertEqual(raised.exception.status, 401)
        self.assertIn("invalid key", str(raised.exception))
        self.assertIn("Check that the API key", str(raised.exception))

    def test_fetch_models_falls_back_to_configured_ids(self):
        self.state.models_status = 500
        self.state.models_error = "server exploded"
        provider = dict(self.provider)
        provider["models"] = ["fallback-model"]
        models = self.fetch(force=True, provider=provider)
        self.assertEqual([model["id"] for model in models], ["fallback-model"])

    def test_chat_completion_success_and_payload(self):
        text = self.chat()
        self.assertEqual(text, "ENHANCED: a cat")

        posts = self.posts()
        self.assertEqual(len(posts), 1)
        payload = posts[0]["payload"]
        self.assertEqual(payload["model"], "test-chat")
        self.assertFalse(payload["stream"])
        self.assertEqual(payload["temperature"], 0.3)
        self.assertEqual(payload["max_tokens"], 64)
        self.assertEqual(
            [message["role"] for message in payload["messages"]],
            ["system", "user"],
        )
        self.assertEqual(
            self.header(posts[0], "Authorization"), "Bearer test-key"
        )

    def test_chat_completion_handles_content_parts(self):
        self.state.chat_content_parts = True
        self.assertEqual(self.chat(), "PART1 PART2")

    def test_chat_completion_merges_system_prompt(self):
        provider = dict(self.provider)
        provider["system_role"] = "merge"
        self.chat(provider=provider)
        payload = self.posts()[0]["payload"]
        self.assertEqual(len(payload["messages"]), 1)
        self.assertEqual(payload["messages"][0]["role"], "user")
        self.assertEqual(
            payload["messages"][0]["content"],
            "Rewrite the prompt.\n\na cat",
        )

    def test_chat_completion_sends_session_header(self):
        provider = dict(self.provider)
        provider["session_header"] = "x-opencode-session"
        provider["session_id"] = "auto"
        self.chat(provider=provider)
        session = self.header(self.posts()[0], "x-opencode-session")
        self.assertTrue(session.startswith("ses_"))
        state = json.loads((self.dir / "state.json").read_text(encoding="utf-8"))
        self.assertEqual(state["sessions"]["mock"], session)

    def test_chat_completion_uses_configured_max_tokens_field(self):
        provider = dict(self.provider)
        provider["max_tokens_field"] = "max_completion_tokens"
        self.chat(provider=provider)
        payload = self.posts()[0]["payload"]
        self.assertNotIn("max_tokens", payload)
        self.assertEqual(payload["max_completion_tokens"], 64)

    def test_chat_completion_uses_session_key_override(self):
        self.chat(api_key_override="session-key")
        posts = self.posts()
        self.assertEqual(
            self.header(posts[0], "Authorization"), "Bearer session-key"
        )

    def test_session_model_fetch_is_memory_only(self):
        models = fetch_models_cached(
            self.name,
            self.provider,
            config_path_override=self.config_file,
            force=True,
            api_key_override="session-key",
            persist=False,
        )
        self.assertEqual([model["id"] for model in models], ["test-chat"])

        get_requests = [
            request for request in self.state.requests if request["method"] == "GET"
        ]
        self.assertEqual(
            self.header(get_requests[0], "Authorization"), "Bearer session-key"
        )
        self.assertFalse(
            (self.dir / "models_cache.json").exists(),
            "ephemeral model lookups must not write a disk cache",
        )

    def test_chat_completion_retries_after_system_rejection(self):
        self.state.system_reject_once = True
        text = self.chat()
        self.assertIn("Rewrite the prompt.", text)
        self.assertIn("a cat", text)
        posts = self.posts()
        self.assertEqual(len(posts), 2)
        second = posts[1]["payload"]
        self.assertEqual(len(second["messages"]), 1)
        self.assertEqual(second["messages"][0]["role"], "user")

    def test_chat_completion_retries_after_max_tokens_rejection(self):
        self.state.max_tokens_reject_once = True
        self.assertEqual(self.chat(), "ENHANCED: a cat")
        posts = self.posts()
        self.assertEqual(len(posts), 2)
        second = posts[1]["payload"]
        self.assertNotIn("max_tokens", second)
        self.assertEqual(second["max_completion_tokens"], 64)

    def test_chat_completion_http_error_is_readable(self):
        self.state.chat_status = 401
        self.state.chat_error = "bad key"
        with self.assertRaises(ApiError) as raised:
            self.chat()
        self.assertEqual(raised.exception.status, 401)
        self.assertIn("bad key", str(raised.exception))
        self.assertIn("Check that the API key", str(raised.exception))


if __name__ == "__main__":
    unittest.main()
