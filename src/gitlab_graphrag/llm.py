"""Thin LLM layer. Everything else depends on the `LLM` protocol, so tests use a fake and
the provider can change by editing one setting (LiteLLM routes the model string)."""

from __future__ import annotations

import json
import os
import re
from typing import Protocol

from gitlab_graphrag.config import Settings


class LLMError(RuntimeError):
    pass


class LLM(Protocol):
    def complete(self, system: str, user: str, *, json_mode: bool = False) -> str: ...


_FENCE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)


def parse_json_object(text: str) -> dict:
    """Parse a model reply as a JSON object, tolerating code fences and surrounding prose."""
    cleaned = _FENCE.sub("", text.strip())
    try:
        value = json.loads(cleaned)
    except json.JSONDecodeError:
        start, end = cleaned.find("{"), cleaned.rfind("}")
        if start == -1 or end <= start:
            raise LLMError(f"model did not return JSON: {text[:200]!r}") from None
        try:
            value = json.loads(cleaned[start : end + 1])
        except json.JSONDecodeError as exc:
            raise LLMError(f"model returned invalid JSON: {exc}") from exc
    if not isinstance(value, dict):
        raise LLMError("model returned JSON that is not an object")
    return value


class LiteLLM:
    def __init__(self, model: str, api_key: str, timeout_s: float = 60.0, retries: int = 3):
        if not api_key:
            raise LLMError("GEMINI_API_KEY is not set in .env")
        self.model, self.api_key = model, api_key
        self.timeout_s, self.retries = timeout_s, retries

    def complete(self, system: str, user: str, *, json_mode: bool = False) -> str:
        # Use the bundled price table; otherwise litellm fetches it from GitHub on import.
        os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "True")
        import litellm  # imported lazily: it is slow to import

        kwargs: dict = {}
        if json_mode:
            kwargs["response_format"] = {"type": "json_object"}
        try:
            response = litellm.completion(
                model=self.model,
                messages=[
                    {"role": "system", "content": system},
                    {"role": "user", "content": user},
                ],
                api_key=self.api_key,
                temperature=0,
                drop_params=True,  # some models (Gemini 3.x) reject temperature; drop, not fail
                timeout=self.timeout_s,
                num_retries=self.retries,
                **kwargs,
            )
        except Exception as exc:  # provider errors are many; callers only need one type
            raise LLMError(f"LLM call failed: {type(exc).__name__}: {exc}") from exc
        return response.choices[0].message.content or ""


def make_llm(settings: Settings) -> LLM:
    return LiteLLM(settings.llm_model, settings.gemini_api_key.get_secret_value())
