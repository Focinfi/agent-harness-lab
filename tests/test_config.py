import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from harness.config import ConfigError, load_env_file, resolve_model_config


class ConfigTest(unittest.TestCase):
    def test_load_env_file_does_not_override(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / ".env"
            path.write_text(
                "# comment\nDEEPSEEK_API_KEY=from-file\nHARNESS_MODEL=\"deepseek-flash\"\n",
                encoding="utf-8",
            )
            with patch.dict(os.environ, {"DEEPSEEK_API_KEY": "from-env"}, clear=False):
                loaded = load_env_file(path)
                self.assertEqual(os.environ["DEEPSEEK_API_KEY"], "from-env")
                self.assertEqual(os.environ["HARNESS_MODEL"], "deepseek-flash")
                self.assertEqual(loaded, 1)

    def test_missing_key_raises(self):
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(ConfigError):
                resolve_model_config("deepseek")

    def test_deepseek_defaults(self):
        with patch.dict(os.environ, {"DEEPSEEK_API_KEY": "sk-test-123456789"}, clear=True):
            config = resolve_model_config("deepseek")
        self.assertEqual(config.base_url, "https://api.deepseek.com")
        self.assertEqual(config.model, "deepseek-flash")
        self.assertEqual(config.thinking, "auto")
        self.assertIn("...", config.masked_key())
        self.assertNotIn("123456789", config.masked_key())

    def test_env_overrides(self):
        env = {
            "DEEPSEEK_API_KEY": "sk-test",
            "HARNESS_MODEL": "deepseek-v4-pro",
            "HARNESS_BASE_URL": "https://example.test/v1/",
            "HARNESS_THINKING": "disabled",
            "HARNESS_PRICE_IN": "1.5",
        }
        with patch.dict(os.environ, env, clear=True):
            config = resolve_model_config("deepseek")
        self.assertEqual(config.model, "deepseek-v4-pro")
        self.assertEqual(config.base_url, "https://example.test/v1")
        self.assertEqual(config.thinking, "disabled")
        self.assertEqual(config.price_in, 1.5)

    def test_custom_provider_requires_base_url(self):
        with patch.dict(os.environ, {"HARNESS_API_KEY": "k"}, clear=True):
            with self.assertRaises(ConfigError):
                resolve_model_config("nope")

    def test_invalid_thinking(self):
        with patch.dict(os.environ, {"DEEPSEEK_API_KEY": "k", "HARNESS_THINKING": "maybe"}, clear=True):
            with self.assertRaises(ConfigError):
                resolve_model_config("deepseek")
