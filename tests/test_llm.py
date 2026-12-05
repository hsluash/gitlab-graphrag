import sys
import types

import pytest

from gitlab_graphrag.llm import LiteLLM, LLMError


def install_fake_litellm(monkeypatch, captured, error=None):
    def completion(**kwargs):
        captured.update(kwargs)
        if error:
            raise error
        message = types.SimpleNamespace(content='{"ok": true}')
        return types.SimpleNamespace(choices=[types.SimpleNamespace(message=message)])

    monkeypatch.setitem(sys.modules, "litellm", types.SimpleNamespace(completion=completion))


def test_completion_passes_key_json_mode_and_drops_unsupported_params(monkeypatch):
    captured = {}
    install_fake_litellm(monkeypatch, captured)
    out = LiteLLM("gemini/x", "secret").complete("sys", "question", json_mode=True)
    assert out == '{"ok": true}'
    assert captured["api_key"] == "secret"
    assert captured["drop_params"] is True
    assert captured["response_format"] == {"type": "json_object"}
    assert captured["messages"][1] == {"role": "user", "content": "question"}


def test_provider_errors_become_llm_errors(monkeypatch):
    install_fake_litellm(monkeypatch, {}, error=RuntimeError("boom"))
    with pytest.raises(LLMError, match="boom"):
        LiteLLM("gemini/x", "secret").complete("s", "u")


def test_missing_key_is_reported_clearly():
    with pytest.raises(LLMError, match="GEMINI_API_KEY"):
        LiteLLM("gemini/x", "")
