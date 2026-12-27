"""The optional LLM adapter, against a fake transport. No test here touches the network."""

import httpx
import pytest

from app import llm


def fake(status, body, seen):
    def handler(request):
        seen.append(request)
        return httpx.Response(status, json=body)
    return httpx.MockTransport(handler)


OK = {"gemini": {"candidates": [{"content": {"parts": [{"text": " notes "}]}}]},
      "openai": {"choices": [{"message": {"content": " notes "}}]}}


@pytest.mark.parametrize("mode", ["gemini", "openai"])
def test_generate(mode):
    seen = []
    cfg = llm.LLMConfig(mode, "k-123")
    assert llm.generate(cfg, "hi", fake(200, OK[mode], seen)) == "notes"
    assert "k-123" not in str(seen[0].url)          # the key travels in a header, never in the URL
    for status, body in [(500, {}), (200, {}), (200, {"candidates": [], "choices": []})]:
        with pytest.raises(llm.LLMError) as err:
            llm.generate(cfg, "hi", fake(status, body, []))
        assert "k-123" not in str(err.value)


def test_local_or_keyless_config_is_disabled():
    assert not llm.config_from_env({}).enabled
    assert not llm.config_from_env({"LLM_MODE": "gemini"}).enabled
    assert llm.config_from_env({"LLM_MODE": "openai", "OPENAI_API_KEY": "x"}).enabled
    with pytest.raises(llm.LLMError):
        llm.generate(llm.LLMConfig("local"), "hi")
