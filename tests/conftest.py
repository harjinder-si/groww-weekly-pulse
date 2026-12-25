"""Shared test setup."""

from __future__ import annotations

from pathlib import Path

import pytest

from src import llm
from src.config import load_config


@pytest.fixture(autouse=True)
def _no_live_llm(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Tests never call a real LLM; LLM paths inject a fake completer."""
    monkeypatch.delenv(load_config().llm.api_key_env, raising=False)
    monkeypatch.setattr(llm, "DOTENV_PATH", tmp_path / "no.env")
