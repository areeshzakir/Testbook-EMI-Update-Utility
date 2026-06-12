"""Tests for fetch_token.load_private_config precedence rules.

Run: python3 -m unittest test_fetch_token -v
"""

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import fetch_token


def write_config(directory: str, **values: str) -> Path:
    path = Path(directory) / ".token_endpoint.env"
    path.write_text("".join(f"{k}={v}\n" for k, v in values.items()), encoding="utf-8")
    return path


class LoadPrivateConfigTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def test_env_var_overrides_file_key(self):
        # Key rotation delivered via env var must beat a stale key on disk.
        path = write_config(self.tmp.name, TOKEN_ENDPOINT_API_KEY="stale-key")
        with patch.dict(os.environ, {"TOKEN_ENDPOINT_API_KEY": "fresh-key"}, clear=False):
            values = fetch_token.load_private_config(path)
        self.assertEqual(values["TOKEN_ENDPOINT_API_KEY"], "fresh-key")

    def test_env_var_overrides_file_url(self):
        path = write_config(
            self.tmp.name,
            TOKEN_ENDPOINT_API_KEY="k",
            TOKEN_ENDPOINT_URL="https://old.example/token",
        )
        with patch.dict(os.environ, {"TOKEN_ENDPOINT_URL": "https://new.example/token"}, clear=False):
            values = fetch_token.load_private_config(path)
        self.assertEqual(values["TOKEN_ENDPOINT_URL"], "https://new.example/token")

    def test_file_key_used_when_env_absent(self):
        path = write_config(self.tmp.name, TOKEN_ENDPOINT_API_KEY="file-key")
        env = {k: v for k, v in os.environ.items() if not k.startswith("TOKEN_ENDPOINT_")}
        with patch.dict(os.environ, env, clear=True):
            values = fetch_token.load_private_config(path)
        self.assertEqual(values["TOKEN_ENDPOINT_API_KEY"], "file-key")

    def test_empty_env_var_falls_back_to_file(self):
        # An exported-but-empty variable must not blank out a valid file key.
        path = write_config(self.tmp.name, TOKEN_ENDPOINT_API_KEY="file-key")
        with patch.dict(os.environ, {"TOKEN_ENDPOINT_API_KEY": ""}, clear=False):
            values = fetch_token.load_private_config(path)
        self.assertEqual(values["TOKEN_ENDPOINT_API_KEY"], "file-key")

    def test_default_url_when_nowhere_set(self):
        path = write_config(self.tmp.name, TOKEN_ENDPOINT_API_KEY="k")
        env = {k: v for k, v in os.environ.items() if not k.startswith("TOKEN_ENDPOINT_")}
        with patch.dict(os.environ, env, clear=True):
            values = fetch_token.load_private_config(path)
        self.assertEqual(values["TOKEN_ENDPOINT_URL"], fetch_token.DEFAULT_TOKEN_ENDPOINT_URL)

    def test_missing_key_raises(self):
        path = Path(self.tmp.name) / ".token_endpoint.env"  # does not exist
        env = {k: v for k, v in os.environ.items() if not k.startswith("TOKEN_ENDPOINT_")}
        with patch.dict(os.environ, env, clear=True):
            with self.assertRaises(RuntimeError):
                fetch_token.load_private_config(path)


if __name__ == "__main__":
    unittest.main()
