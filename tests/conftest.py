"""Shared test setup."""

from __future__ import annotations

from pathlib import Path

import pytest

from src import llm
from src.config import RECIPIENT_ENV, load_config

TEST_RECIPIENT = "pulse-test@groww-team.in"


@pytest.fixture(autouse=True)
def _no_live_llm(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Tests never call a real LLM; LLM paths inject a fake completer."""
    monkeypatch.setenv(RECIPIENT_ENV, TEST_RECIPIENT)
    monkeypatch.delenv(load_config().llm.api_key_env, raising=False)
    monkeypatch.setattr(llm, "DOTENV_PATH", tmp_path / "no.env")
