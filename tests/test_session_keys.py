from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path

os.environ.setdefault("OPENPROMPTENHANCER_NO_PREFETCH", "1")
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from OpenPromptEnhancer.session_keys import (  # noqa: E402
    clear_all_session_keys,
    clear_session_key,
    get_session_key,
    has_session_key,
    set_session_key,
)


class SessionKeyTests(unittest.TestCase):
    def setUp(self):
        clear_all_session_keys()

    def tearDown(self):
        clear_all_session_keys()

    def test_set_get_and_clear(self):
        self.assertFalse(has_session_key("go"))
        set_session_key("go", "session-secret")
        self.assertEqual(get_session_key("go"), "session-secret")
        self.assertTrue(has_session_key("go"))
        clear_session_key("go")
        self.assertEqual(get_session_key("go"), "")
        self.assertFalse(has_session_key("go"))

    def test_providers_are_independent(self):
        set_session_key("go", "go-key")
        set_session_key("openai", "openai-key")
        self.assertEqual(get_session_key("go"), "go-key")
        self.assertEqual(get_session_key("openai"), "openai-key")
        clear_session_key("go")
        self.assertEqual(get_session_key("go"), "")
        self.assertEqual(get_session_key("openai"), "openai-key")

    def test_empty_key_clears(self):
        set_session_key("go", "session-secret")
        set_session_key("go", "  ")
        self.assertFalse(has_session_key("go"))

    def test_unknown_provider_returns_empty(self):
        self.assertEqual(get_session_key("missing"), "")
        self.assertFalse(has_session_key("missing"))


if __name__ == "__main__":
    unittest.main()
