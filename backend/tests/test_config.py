from __future__ import annotations

import os

import pytest

from sensei import config
from sensei.config import Settings


class TestConfig:
    def test_default_settings(self):
        s = Settings()
        assert s.model_provider == "auto"
        assert s.compression_enabled is True
        assert s.memory_enabled is True
        assert s.host == "127.0.0.1"
        assert s.port == 7000

    def test_multi_provider_defaults(self):
        s = Settings()
        assert s.api_provider == "openrouter"
        assert s.ollama_host == "http://localhost:11434"
        assert s.ollama_model == "qwen3.5:9b"
        assert s.openrouter_api_base_url == "https://openrouter.ai/api/v1"
        assert s.zai_api_base_url == "https://api.z.ai/api/paas/v4"

    def test_security_defaults(self):
        s = Settings()
        assert s.auth_enabled is False
        assert s.rate_limit_enabled is True
        assert s.rate_limit_requests == 60
        assert s.max_message_length == 32768
        assert s.data_encryption_enabled is True

    def test_session_defaults(self):
        s = Settings()
        assert s.session_timeout_minutes == 60
        assert s.session_dir == ".sensei_sessions"

    def test_cors_origin_list(self):
        s = Settings()
        origins = s.cors_origin_list
        assert isinstance(origins, list)
        assert "http://localhost:5173" in origins

    def test_env_override(self, monkeypatch):
        monkeypatch.setenv("SENSEI_PORT", "8000")
        monkeypatch.setenv("SENSEI_AUTH_ENABLED", "true")
        s = Settings()
        assert s.port == 8000
        assert s.auth_enabled is True


class TestReading:
    """The settings loader: environment first, then `.env`, typed and checked."""

    def _settings(self, tmp_path, monkeypatch, text: str, **env: str):
        for key in list(os.environ):
            if key.upper().startswith("SENSEI_"):
                monkeypatch.delenv(key)
        for key, value in env.items():
            monkeypatch.setenv(key, value)
        path = tmp_path / ".env"
        path.write_text(text, encoding="utf-8")
        monkeypatch.setattr(config, "ENV_PATH", path)
        return Settings()

    def test_env_file_is_read(self, tmp_path, monkeypatch):
        s = self._settings(tmp_path, monkeypatch, "SENSEI_PORT=7005\nSENSEI_AUTH_ENABLED=on\n")
        assert s.port == 7005
        assert s.auth_enabled is True

    def test_environment_wins_over_the_file(self, tmp_path, monkeypatch):
        s = self._settings(tmp_path, monkeypatch, "SENSEI_PORT=7005\n", SENSEI_PORT="7006")
        assert s.port == 7006

    def test_dotenv_syntax(self, tmp_path, monkeypatch):
        text = (
            "﻿# comment\n"
            "export SENSEI_HOST='0.0.0.0'  # trailing\n"
            'SENSEI_OLLAMA_MODEL="a \\"b\\""\n'
            "SENSEI_OLLAMA_HOST=${SENSEI_HOST}:1 # note\n"
            "sensei_rate_limit_requests=5\n"
            "SENSEI_NOT_A_SETTING=1\n"
        )
        s = self._settings(tmp_path, monkeypatch, text)
        assert s.host == "0.0.0.0"
        assert s.ollama_model == 'a "b"'
        assert s.ollama_host == "0.0.0.0:1"
        assert s.rate_limit_requests == 5

    def test_a_missing_file_means_defaults(self, tmp_path, monkeypatch):
        monkeypatch.setattr(config, "ENV_PATH", tmp_path / "nothing")
        assert Settings().port == 7000

    def test_bad_values_fail_loudly(self, tmp_path, monkeypatch):
        for text in (
            "SENSEI_PORT=abc\n",
            "SENSEI_AUTH_ENABLED=maybe\n",
            "SENSEI_MODEL_PROVIDER=LOCAL\n",
        ):
            with pytest.raises(ValueError, match="SENSEI_"):
                self._settings(tmp_path, monkeypatch, text)

    def test_defaults_lists_every_setting(self):
        defaults = Settings.defaults()
        assert defaults["port"] == 7000
        assert "cors_origin_list" not in defaults
        assert len(defaults) > 150
