"""Optional LLM adapter: one function per provider, plain httpx, no SDK or framework.

Used only to write the study-notes text. The verifier judges LLM output exactly like local output, and any failure
falls back to local mode (the caller logs LLM_FALLBACK). Card text never enters a prompt.
"""

from __future__ import annotations

from dataclasses import dataclass

import httpx

DEFAULT_MODELS = {"gemini": "gemini-3.5-flash-lite", "openai": "gpt-6-luna"}   # override with LLM_MODEL
TIMEOUT_S = 8.0   # below config.step_timeout_s, so a slow provider falls back to local instead of timing out the step


class LLMError(Exception):
    pass


@dataclass(frozen=True)
class LLMConfig:
    mode: str                 # "local" | "gemini" | "openai"
    api_key: str = ""
    model: str = ""

    @property
    def enabled(self) -> bool:
        return self.mode in DEFAULT_MODELS and bool(self.api_key)


def generate(cfg: LLMConfig, prompt: str, transport: httpx.BaseTransport | None = None) -> str:
    """Return the model's text, or raise LLMError. `transport` lets tests run without a network."""
    if not cfg.enabled:
        raise LLMError(f"LLM mode {cfg.mode!r} is not enabled (missing key?)")
    model = cfg.model or DEFAULT_MODELS[cfg.mode]
    try:
        with httpx.Client(timeout=TIMEOUT_S, transport=transport) as client:
            if cfg.mode == "gemini":
                r = client.post(f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
                                headers={"x-goog-api-key": cfg.api_key},
                                json={"contents": [{"parts": [{"text": prompt}]}]})
                r.raise_for_status()
                text = r.json()["candidates"][0]["content"]["parts"][0]["text"]
            else:
                r = client.post("https://api.openai.com/v1/chat/completions",
                                headers={"Authorization": f"Bearer {cfg.api_key}"},
                                json={"model": model, "messages": [{"role": "user", "content": prompt}]})
                r.raise_for_status()
                text = r.json()["choices"][0]["message"]["content"]
    except (httpx.HTTPError, KeyError, IndexError, TypeError, ValueError) as err:
        raise LLMError(f"{cfg.mode} call failed: {type(err).__name__}") from None
    if not isinstance(text, str) or not text.strip():
        raise LLMError(f"{cfg.mode} returned no text")
    return text.strip()


def config_from_env(env: dict[str, str]) -> LLMConfig:
    mode = env.get("LLM_MODE", "local").lower()
    key = env.get("GEMINI_API_KEY", "") if mode == "gemini" else env.get("OPENAI_API_KEY", "") if mode == "openai" else ""
    return LLMConfig(mode, key, env.get("LLM_MODEL", ""))
