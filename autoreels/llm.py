"""Free LLM access: Google Gemini (free tier) first, Groq (free tier) as fallback.

Model names change often, so we try a list of candidates (aliases first) and fall through on
"model not found / not allowed / quota" errors. Override with GEMINI_MODEL / GROQ_MODEL secrets.
"""
from __future__ import annotations

import json
import re
from typing import Any

from .config import Config
from .util import FatalError, RetryableError, http, log, retry

GEMINI_BASE = "https://generativelanguage.googleapis.com/v1beta"
GROQ_BASE = "https://api.groq.com/openai/v1"

GEMINI_DEFAULT_MODELS = ["gemini-flash-latest", "gemini-flash-lite-latest", "gemini-2.5-flash", "gemini-2.5-flash-lite"]
GROQ_DEFAULT_MODELS = ["llama-3.3-70b-versatile", "openai/gpt-oss-120b", "openai/gpt-oss-20b", "llama-3.1-8b-instant"]


def parse_json(text: str) -> dict:
    """Extract the first JSON object from model output (tolerates code fences / chatter)."""
    text = text.strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.I | re.S).strip()
    try:
        obj = json.loads(text)
    except json.JSONDecodeError:
        start, end = text.find("{"), text.rfind("}")
        if start == -1 or end <= start:
            raise RetryableError("LLM did not return JSON")
        try:
            obj = json.loads(text[start:end + 1])
        except json.JSONDecodeError as e:
            raise RetryableError(f"LLM returned invalid JSON: {e}") from e
    if not isinstance(obj, dict):
        raise RetryableError("LLM JSON is not an object")
    return obj


class LLM:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.gemini_key = cfg.secret("GEMINI_API_KEY")
        self.groq_key = cfg.secret("GROQ_API_KEY")
        if not (self.gemini_key or self.groq_key):
            raise FatalError("No LLM key: add GEMINI_API_KEY and/or GROQ_API_KEY as GitHub Secrets")

    # ---- providers ----
    def _gemini(self, model: str, system: str, prompt: str, temperature: float) -> str:
        body = {
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {"temperature": temperature, "responseMimeType": "application/json"},
        }
        r = http("POST", f"{GEMINI_BASE}/models/{model}:generateContent", json=body, timeout=90,
                 headers={"x-goog-api-key": self.gemini_key})
        data = r.json()
        try:
            parts = data["candidates"][0]["content"]["parts"]
            return "".join(p.get("text", "") for p in parts)
        except (KeyError, IndexError, TypeError):
            reason = data.get("promptFeedback") or data.get("candidates", [{}])[0].get("finishReason")
            raise RetryableError(f"Gemini returned no text ({reason})")

    def _groq(self, model: str, system: str, prompt: str, temperature: float) -> str:
        body = {
            "model": model, "temperature": temperature,
            "response_format": {"type": "json_object"},
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}],
        }
        r = http("POST", f"{GROQ_BASE}/chat/completions", json=body, timeout=90,
                 headers={"Authorization": f"Bearer {self.groq_key}"})
        try:
            return r.json()["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError):
            raise RetryableError("Groq returned no text")

    def _models(self, provider: str) -> list[str]:
        override = self.cfg.secret("GEMINI_MODEL" if provider == "gemini" else "GROQ_MODEL")
        if override:
            return [override]
        return GEMINI_DEFAULT_MODELS if provider == "gemini" else GROQ_DEFAULT_MODELS

    # ---- public ----
    def generate_json(self, system: str, prompt: str, temperature: float = 0.9) -> dict:
        """Return a parsed JSON object. Tries Gemini models, then Groq models."""
        errors: list[str] = []
        providers = []
        if self.gemini_key:
            providers.append(("gemini", self._gemini))
        if self.groq_key:
            providers.append(("groq", self._groq))
        for name, fn in providers:
            for model in self._models(name):
                try:
                    def call() -> dict:
                        return parse_json(fn(model, system, prompt, temperature))
                    result = retry(call, attempts=3, base=3.0, what=f"{name}:{model}")
                    log.info("LLM ok: %s / %s", name, model)
                    return result
                except FatalError as e:
                    errors.append(f"{name}:{model}: {str(e)[:160]}")
                    log.warning("LLM %s/%s unusable (%s) - trying next", name, model, str(e)[:120])
                except RetryableError as e:
                    errors.append(f"{name}:{model}: {str(e)[:160]}")
                    log.warning("LLM %s/%s kept failing (%s) - trying next", name, model, str(e)[:120])
        raise FatalError("All LLM providers failed: " + " | ".join(errors))


def check_json_shape(obj: dict, required: dict[str, type]) -> list[str]:
    """Return a list of problems (empty if the object matches the required keys/types)."""
    problems = []
    for key, typ in required.items():
        if key not in obj:
            problems.append(f"missing '{key}'")
        elif not isinstance(obj[key], typ):
            problems.append(f"'{key}' must be {typ.__name__}")
    return problems


def as_list(value: Any) -> list:
    return value if isinstance(value, list) else []
