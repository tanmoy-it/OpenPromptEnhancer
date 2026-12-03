from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

os.environ.setdefault("OPENPROMPTENHANCER_NO_PREFETCH", "1")

# The package lives in F:\ComfyKaggle\OpenPromptEnhancer; tests are one level
# inside it. Add the package's parent so "OpenPromptEnhancer" is importable.
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from OpenPromptEnhancer import (  # noqa: E402
    NODE_CLASS_MAPPINGS,
    NODE_DISPLAY_NAME_MAPPINGS,
    NO_MODELS_PLACEHOLDER,
    PromptEnhancer,
)
from OpenPromptEnhancer.client import ApiError  # noqa: E402
from OpenPromptEnhancer.session_keys import (  # noqa: E402
    clear_session_key,
    set_session_key,
)


class NodeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.dir = Path(self.temp.name)
        self.config_file = self.dir / "config.json"
        self.write_config(models=["fallback-model"])
        clear_session_key("mock")

        self.env = patch.dict(
            os.environ,
            {
                "OPENPROMPTENHANCER_CONFIG": str(self.config_file),
                "OPENPROMPTENHANCER_NO_PREFETCH": "1",
            },
        )
        self.env.start()
        self.addCleanup(self.env.stop)

    def tearDown(self):
        clear_session_key("mock")
        super().tearDown()

    def write_config(self, models, default_model=""):
        self.config_file.write_text(
            json.dumps(
                {
                    "active": "mock",
                    "fetch_models_on_startup": False,
                    "providers": {
                        "mock": {
                            "base_url": "http://127.0.0.1:1/v1",
                            "models_url": "http://127.0.0.1:1/v1/models",
                            "api_key": "test-key",
                            "models": models,
                            "default_model": default_model,
                        }
                    },
                }
            ),
            encoding="utf-8",
        )

    def test_node_is_registered(self):
        self.assertIn("OpenPromptEnhancer", NODE_CLASS_MAPPINGS)
        self.assertEqual(
            NODE_DISPLAY_NAME_MAPPINGS["OpenPromptEnhancer"],
            "Prompt Enhancer (OpenAI Compatible)",
        )

    def test_input_types_lists_configured_models(self):
        inputs = PromptEnhancer.INPUT_TYPES()
        self.assertEqual(
            inputs["required"]["model"][0], ["fallback-model"]
        )
        self.assertIn("model_override", inputs["optional"])

    def test_input_types_uses_preferred_default_model(self):
        self.write_config(models=["alpha", "beta"], default_model="beta")
        inputs = PromptEnhancer.INPUT_TYPES()
        self.assertEqual(inputs["required"]["model"][1]["default"], "beta")

    def test_input_types_uses_placeholder_without_models(self):
        self.write_config(models=[])
        inputs = PromptEnhancer.INPUT_TYPES()
        self.assertEqual(
            inputs["required"]["model"][0], [NO_MODELS_PLACEHOLDER]
        )

    def test_validate_inputs(self):
        self.assertTrue(PromptEnhancer.VALIDATE_INPUTS("fallback-model"))
        self.assertIsInstance(
            PromptEnhancer.VALIDATE_INPUTS(NO_MODELS_PLACEHOLDER), str
        )
        self.assertTrue(
            PromptEnhancer.VALIDATE_INPUTS(
                NO_MODELS_PLACEHOLDER, model_override="fallback-model"
            )
        )
        self.assertIsInstance(PromptEnhancer.VALIDATE_INPUTS(""), str)

    def test_enhance_returns_text_and_ui_preview(self):
        node = PromptEnhancer()
        with patch(
            "OpenPromptEnhancer.chat_completion",
            new=AsyncMock(return_value="enhanced text"),
        ) as mocked:
            result = asyncio.run(
                node.enhance(
                    "Rewrite it.",
                    "a cat",
                    "fallback-model",
                    0.7,
                    64,
                    1,
                )
            )

        self.assertEqual(result["result"], ("enhanced text",))
        self.assertEqual(result["ui"]["text"], ["enhanced text"])
        kwargs = mocked.await_args.kwargs
        self.assertEqual(kwargs["model"], "fallback-model")
        self.assertEqual(kwargs["prompt"], "a cat")
        self.assertEqual(kwargs["system_prompt"], "Rewrite it.")
        self.assertEqual(kwargs["temperature"], 0.7)
        self.assertEqual(kwargs["max_tokens"], 64)
        self.assertTrue(str(kwargs["config_path_override"]).endswith("config.json"))

    def test_enhance_rejects_empty_prompt(self):
        node = PromptEnhancer()
        with self.assertRaises(RuntimeError):
            asyncio.run(
                node.enhance("sys", "   ", "fallback-model", 0.7, 64, 1)
            )

    def test_enhance_rejects_placeholder_without_override(self):
        node = PromptEnhancer()
        with self.assertRaises(RuntimeError):
            asyncio.run(
                node.enhance(
                    "sys", "a cat", NO_MODELS_PLACEHOLDER, 0.7, 64, 1
                )
            )

    def test_enhance_uses_model_override(self):
        node = PromptEnhancer()
        with patch(
            "OpenPromptEnhancer.chat_completion",
            new=AsyncMock(return_value="enhanced"),
        ) as mocked:
            asyncio.run(
                node.enhance(
                    "sys",
                    "a cat",
                    NO_MODELS_PLACEHOLDER,
                    0.7,
                    64,
                    1,
                    model_override="custom-model",
                )
            )
        self.assertEqual(mocked.await_args.kwargs["model"], "custom-model")

    def test_enhance_passes_session_key_to_client(self):
        set_session_key("mock", "session-key")
        node = PromptEnhancer()
        with patch(
            "OpenPromptEnhancer.chat_completion",
            new=AsyncMock(return_value="enhanced"),
        ) as mocked:
            asyncio.run(
                node.enhance("sys", "a cat", "fallback-model", 0.7, 64, 1)
            )
        self.assertEqual(
            mocked.await_args.kwargs["api_key_override"], "session-key"
        )

    def test_enhance_wraps_api_errors(self):
        node = PromptEnhancer()
        with patch(
            "OpenPromptEnhancer.chat_completion",
            new=AsyncMock(side_effect=ApiError("boom", 401)),
        ):
            with self.assertRaises(RuntimeError) as raised:
                asyncio.run(
                    node.enhance(
                        "sys", "a cat", "fallback-model", 0.7, 64, 1
                    )
                )
        self.assertIn("boom", str(raised.exception))


if __name__ == "__main__":
    unittest.main()
