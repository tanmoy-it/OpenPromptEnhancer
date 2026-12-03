from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("OPENPROMPTENHANCER_NO_PREFETCH", "1")

# Make the package importable both from F:\ComfyKaggle (the development
# workspace) and from a checkout whose root folder is the package itself.
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from OpenPromptEnhancer.config import (  # noqa: E402
    ConfigError,
    config_path,
    load_config,
    normalize_base_url,
    normalize_models_url,
    resolve_api_key,
    resolve_session_id,
    state_path,
)


class ConfigTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.dir = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def write_config(self, data: dict, name: str = "config.json") -> Path:
        path = self.dir / name
        path.write_text(json.dumps(data), encoding="utf-8")
        return path

    def provider(self, **overrides):
        provider = {
            "label": "Mock",
            "base_url": "https://example.test/v1",
            "models_url": "https://example.test/v1/models",
            "api_key": "test-key",
            "models": [],
        }
        provider.update(overrides)
        return provider

    def test_env_placeholder_expands(self):
        path = self.write_config(
            {
                "active": "mock",
                "providers": {"mock": self.provider(api_key="${TEST_KEY}")},
            }
        )
        with patch.dict(os.environ, {"TEST_KEY": "secret-value"}):
            config = load_config(path)
            provider = config["providers"]["mock"]
            self.assertEqual(resolve_api_key(provider), "secret-value")

    def test_missing_env_reports_variable(self):
        path = self.write_config(
            {
                "active": "mock",
                "providers": {"mock": self.provider(api_key="${MISSING_TEST_KEY}")},
            }
        )
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("MISSING_TEST_KEY", None)
            config = load_config(path)
            provider = config["providers"]["mock"]
            with self.assertRaises(ConfigError) as raised:
                resolve_api_key(provider, required=True)
            self.assertIn("MISSING_TEST_KEY", str(raised.exception))
            self.assertEqual(
                resolve_api_key(provider, required=False, warn=False), ""
            )

    def test_base_and_models_url_normalization(self):
        self.assertEqual(
            normalize_base_url("https://example.test/v1/chat/completions/"),
            "https://example.test/v1",
        )
        self.assertEqual(
            normalize_base_url("https://example.test/v1/models"),
            "https://example.test/v1",
        )
        self.assertEqual(
            normalize_models_url("", "https://example.test/v1"),
            "https://example.test/v1/models",
        )
        self.assertEqual(
            normalize_models_url("https://example.test/v1", "https://example.test/v1"),
            "https://example.test/v1/models",
        )
        self.assertEqual(
            normalize_models_url(
                "http://127.0.0.1:11434/api/tags", "http://127.0.0.1:11434/v1"
            ),
            "http://127.0.0.1:11434/api/tags",
        )

    def test_session_id_is_stable_and_persisted(self):
        path = self.write_config(
            {
                "active": "go",
                "providers": {
                    "go": self.provider(
                        session_header="x-opencode-session",
                        session_id="auto",
                    )
                },
            }
        )
        config = load_config(path)
        provider = config["providers"]["go"]
        first = resolve_session_id("go", provider, config_path_override=path)
        second = resolve_session_id("go", provider, config_path_override=path)
        self.assertTrue(first.startswith("ses_"))
        self.assertEqual(first, second)
        state = json.loads(state_path(path).read_text(encoding="utf-8"))
        self.assertEqual(state["sessions"]["go"], first)

    def test_explicit_session_id_is_used(self):
        path = self.write_config(
            {
                "active": "go",
                "providers": {
                    "go": self.provider(
                        session_header="x-opencode-session",
                        session_id="ses_fixed",
                    )
                },
            }
        )
        provider = load_config(path)["providers"]["go"]
        self.assertEqual(
            resolve_session_id("go", provider, config_path_override=path),
            "ses_fixed",
        )

    def test_missing_config_is_created_from_example(self):
        path = self.dir / "new_config.json"
        config = load_config(path)
        self.assertTrue(path.exists())
        self.assertEqual(config["active"], "opencode-go")
        self.assertIn("opencode-go", config["providers"])
        self.assertEqual(
            config["providers"]["opencode-go"]["base_url"],
            "https://opencode.ai/inference/go/openai/v1",
        )

    def test_single_provider_shorthand(self):
        path = self.write_config(
            {
                "base_url": "https://example.test/v1",
                "models_url": "https://example.test/v1/models",
                "api_key": "test-key",
            }
        )
        config = load_config(path)
        self.assertEqual(config["active"], "default")
        self.assertIn("default", config["providers"])

    def test_unknown_active_provider_raises(self):
        path = self.write_config(
            {
                "active": "missing",
                "providers": {"mock": self.provider()},
            }
        )
        with self.assertRaises(ConfigError):
            load_config(path)

    def test_provider_defaults_are_filled(self):
        path = self.write_config(
            {
                "active": "mock",
                "providers": {"mock": {"base_url": "https://example.test/v1"}},
            }
        )
        provider = load_config(path)["providers"]["mock"]
        self.assertEqual(provider["timeout_seconds"], 120.0)
        self.assertEqual(provider["models_timeout_seconds"], 15.0)
        self.assertEqual(provider["system_role"], "system")
        self.assertEqual(provider["max_tokens_field"], "max_tokens")
        self.assertEqual(provider["default_model"], "")
        self.assertTrue(provider["models_url"].endswith("/v1/models"))

    def test_config_path_uses_environment_override(self):
        path = self.dir / "override.json"
        with patch.dict(os.environ, {"OPENPROMPTENHANCER_CONFIG": str(path)}):
            self.assertEqual(config_path(), path.resolve())


if __name__ == "__main__":
    unittest.main()
