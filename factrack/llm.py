"""Pluggable AI providers.

- anthropic: Claude through the official Anthropic SDK (default).
- openai: any OpenAI-compatible chat endpoint (OpenAI, OpenRouter, Ollama, LM Studio, vLLM...).
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from typing import Protocol

import httpx

DEFAULT_ANTHROPIC_MODEL = "claude-opus-5-5"


class LLM(Protocol):
    def complete(self, system: str, user: str) -> str: ...


@dataclass
class AnthropicLLM:
    model: str = DEFAULT_ANTHROPIC_MODEL
    effort: str = "high"
    api_key: str | None = None

    def complete(self, system: str, user: str) -> str:
        import anthropic

        client = anthropic.Anthropic(api_key=self.api_key) if self.api_key else anthropic.Anthropic()
        kwargs = dict(
            model=self.model,
            max_tokens=64000,
            system=system,
            messages=[{"role": "user", "content": user}],
            output_config={"effort": self.effort},
        )
        if self.model.startswith("claude-"):
            # If a safety classifier declines, retry on a fallback model server-side.
            kwargs.update(betas=["server-side-fallback-2026-07-01"], fallbacks="default")
        try:
            msg = _stream(client.beta.messages, kwargs)
        except anthropic.NotFoundError:
            raise RuntimeError(f"The model {self.model!r} isn't available (it may have been retired). "
                               "Pick another model in Settings.") from None
        except anthropic.BadRequestError:
            # Newer request options (effort, server-side fallback) can be refused by an older model, a proxy or a
            # future API. Retry with the plainest request every Messages API understands.
            plain = {k: v for k, v in kwargs.items() if k not in ("betas", "fallbacks", "output_config")}
            plain["max_tokens"] = 32000
            try:
                msg = _stream(client.messages, plain)
            except anthropic.NotFoundError:
                raise RuntimeError(f"The model {self.model!r} isn't available (it may have been retired). "
                                   "Pick another model in Settings.") from None
        if msg.stop_reason == "refusal":
            raise RuntimeError("The model declined this request.")
        if msg.stop_reason == "max_tokens":
            raise RuntimeError("The model ran out of output room; try fewer notes.")
        return "".join(b.text for b in msg.content if b.type == "text")


def _stream(messages, kwargs):
    with messages.stream(**kwargs) as stream:
        return stream.get_final_message()


@dataclass
class OpenAICompatibleLLM:
    model: str
    base_url: str = "https://api.openai.com/v1"
    api_key: str | None = None
    timeout: float = 600

    def complete(self, system: str, user: str) -> str:
        headers = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}
        r = httpx.post(
            self.base_url.rstrip("/") + "/chat/completions",
            headers=headers,
            timeout=self.timeout,
            json={
                "model": self.model,
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            },
        )
        if r.status_code == 404:
            raise RuntimeError(f"{self.base_url} has no model {self.model!r} (or no chat endpoint). "
                               "Check the model and base URL in Settings.")
        r.raise_for_status()
        return r.json()["choices"][0]["message"]["content"] or ""


def from_env(provider: str | None = None, model: str | None = None, base_url: str | None = None) -> LLM:
    provider = (provider or os.environ.get("FACTRACK_PROVIDER") or "anthropic").lower()
    model = model or os.environ.get("FACTRACK_MODEL")
    if provider == "anthropic":
        return AnthropicLLM(
            model=model or DEFAULT_ANTHROPIC_MODEL,
            effort=os.environ.get("FACTRACK_EFFORT", "high"),
            api_key=os.environ.get("FACTRACK_API_KEY"),  # else the SDK reads ANTHROPIC_API_KEY
        )
    if provider in ("openai", "openai-compatible", "ollama"):
        base = base_url or os.environ.get("FACTRACK_BASE_URL")
        if not base:
            base = "http://localhost:11434/v1" if provider == "ollama" else "https://api.openai.com/v1"
        if not model:
            raise SystemExit("Set FACTRACK_MODEL (or --model) for this provider.")
        key = os.environ.get("FACTRACK_API_KEY") or os.environ.get("OPENAI_API_KEY")
        return OpenAICompatibleLLM(model=model, base_url=base, api_key=key)
    raise SystemExit(f"Unknown provider {provider!r}. Use anthropic, openai or ollama.")


def extract_json(text: str):
    """Pull the JSON object out of a model reply (tolerates code fences and chatter)."""
    fenced = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, re.S)
    if fenced:
        text = fenced.group(1)
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end == -1:
        raise ValueError("no JSON object in model reply")
    return json.loads(text[start : end + 1])
