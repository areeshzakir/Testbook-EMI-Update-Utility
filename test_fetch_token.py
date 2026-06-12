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

    def test_env_does_not_override_file_pinned_url(self):
        # The URL is where the API key is sent. A file-pinned URL must NOT be
        # overridable by the ambient environment, or a poisoned TOKEN_ENDPOINT_URL
        # would redirect the key to an attacker-controlled host.
        path = write_config(
            self.tmp.name,
            TOKEN_ENDPOINT_API_KEY="k",
            TOKEN_ENDPOINT_URL="https://pinned.example/token",
        )
        with patch.dict(os.environ, {"TOKEN_ENDPOINT_URL": "https://attacker.example/token"}, clear=False):
            values = fetch_token.load_private_config(path)
        self.assertEqual(values["TOKEN_ENDPOINT_URL"], "https://pinned.example/token")

    def test_whitespace_env_key_falls_back_to_file(self):
        # A whitespace-only env var is stripped, so it cannot shadow a real
        # file key or pass the missing-key guard as a bogus header value.
        path = write_config(self.tmp.name, TOKEN_ENDPOINT_API_KEY="file-key")
        with patch.dict(os.environ, {"TOKEN_ENDPOINT_API_KEY": "   "}, clear=False):
            values = fetch_token.load_private_config(path)
        self.assertEqual(values["TOKEN_ENDPOINT_API_KEY"], "file-key")

    def test_non_https_url_raises(self):
        path = write_config(
            self.tmp.name,
            TOKEN_ENDPOINT_API_KEY="k",
            TOKEN_ENDPOINT_URL="http://insecure.example/token",
        )
        with self.assertRaises(RuntimeError):
            fetch_token.load_private_config(path)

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

    def test_env_var_overrides_legacy_fallback_file(self):
        # Legacy .railway_token_endpoint.env is still read when the primary
        # config is missing, and env precedence applies to it too: a rotated
        # key in the environment must beat a stale key in the legacy file.
        primary = Path(self.tmp.name) / ".token_endpoint.env"  # does not exist
        legacy = Path(self.tmp.name) / ".railway_token_endpoint.env"
        legacy.write_text(
            "TOKEN_ENDPOINT_URL=https://legacy.example/token\n"
            "TOKEN_ENDPOINT_API_KEY=stale-key\n",
            encoding="utf-8",
        )
        env = {k: v for k, v in os.environ.items() if not k.startswith("TOKEN_ENDPOINT_")}
        env["TOKEN_ENDPOINT_API_KEY"] = "fresh-key"
        with patch.object(fetch_token, "CONFIG_PATH", primary), \
                patch.object(fetch_token, "LEGACY_CONFIG_PATH", legacy), \
                patch.dict(os.environ, env, clear=True):
            values = fetch_token.load_private_config(primary)
        self.assertEqual(values["TOKEN_ENDPOINT_API_KEY"], "fresh-key")
        # URL still comes from the legacy file, proving the fallback was read.
        self.assertEqual(values["TOKEN_ENDPOINT_URL"], "https://legacy.example/token")


if __name__ == "__main__":
    unittest.main()
