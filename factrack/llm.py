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


# Each provider's starting model and base URL, filled in when someone switches provider.
AI_DEFAULTS = {
    "none": ("", ""),
    "anthropic": (DEFAULT_ANTHROPIC_MODEL, ""),
    "openai": ("gpt-5", "https://api.openai.com/v1"),
    "ollama": ("llama3.1:70b", ""),
}


def ai_mismatch(s) -> str:
    """A sentence when the saved model or key belongs to a different provider than the one chosen, else ''."""
    model, key = (s.ai_model or "").strip().lower(), (s.ai_api_key or "").strip()
    if s.ai_provider == "anthropic":
        if model and "claude" not in model:
            return (f"{s.ai_model!r} isn't a Claude model. Use a Claude model such as {DEFAULT_ANTHROPIC_MODEL}, or "
                    "switch the AI provider to OpenAI-compatible.")
        if key.startswith("sk-") and not key.startswith("sk-ant-"):
            return ("The saved key looks like an OpenAI key, but the AI provider is Claude. Paste a key from "
                    "console.anthropic.com, or switch the AI provider to OpenAI-compatible.")
    if s.ai_provider == "openai" and "api.openai.com" in (s.ai_base_url or "api.openai.com"):
        if model.startswith("claude"):
            return (f"{s.ai_model!r} is a Claude model, but the provider is OpenAI. Switch the AI provider to "
                    "Claude (Anthropic), or use an OpenAI model such as gpt-5.")
        if key.startswith("sk-ant-"):
            return ("The saved key looks like an Anthropic key, but the provider is OpenAI. Paste a key from "
                    "platform.openai.com, or switch the AI provider to Claude (Anthropic).")
    return ""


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


class ProviderError(RuntimeError):
    """An AI provider's refusal, with its own reason (status, error code, message)."""

    def __init__(self, status: int, code: str, message: str):
        super().__init__(f"{status} {code}: {message}".replace(" : ", ": "))
        self.status, self.code, self.message = status, code, message


NO_CREDIT = ("The key works, but the account has no API credit. API use is billed separately from a ChatGPT or "
             "Claude subscription: add credits on the provider's billing page (console.anthropic.com or "
             "platform.openai.com), then press Test again.")


def explain(e: Exception) -> str:
    """What an AI failure means for the person, in a sentence, followed by the provider's own words."""
    status = getattr(e, "status", None) or getattr(e, "status_code", None)
    text = str(getattr(e, "message", "") or e)
    code = str(getattr(e, "code", "") or "")
    body = getattr(e, "body", None)
    if isinstance(body, dict):  # Anthropic's SDK keeps the response body
        inner = body.get("error") if isinstance(body.get("error"), dict) else body
        text = str(inner.get("message") or text)
        code = code or str(inner.get("type") or "")
    low = (text + " " + code).lower()
    if "credit balance" in low or "insufficient_quota" in low or "exceeded your current quota" in low or \
            "billing" in low:
        hint = NO_CREDIT
    elif status == 401 or "invalid x-api-key" in low or "invalid_api_key" in low or "authentication" in low:
        hint = "The provider didn't accept this key. Check that you pasted all of it, from the right account."
    elif status == 403 or "permission" in low:
        hint = ("This account isn't allowed to use that model. Pick another model in Settings (OpenAI asks some "
                "accounts to verify their organization before its newest models work).")
    elif status == 429 or "rate" in low:
        hint = "The provider is limiting how fast this account can make requests. Wait a minute and try again."
    elif status and int(status) >= 500:
        hint = "The provider is having trouble right now. Try again in a few minutes."
    else:
        return f"{type(e).__name__}: {text[:300]}"
    return f"{hint} (The provider said: {text[:200]})"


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
        if r.status_code >= 400:
            try:
                err = r.json().get("error") or {}
                err = err if isinstance(err, dict) else {"message": str(err)}
            except ValueError:
                err = {}
            raise ProviderError(r.status_code, str(err.get("code") or err.get("type") or ""),
                                str(err.get("message") or r.reason_phrase))
        try:
            return r.json()["choices"][0]["message"]["content"] or ""
        except (ValueError, KeyError, IndexError, TypeError) as e:  # a proxy's login page, or a server that isn't one
            raise RuntimeError(f"{self.base_url} didn't answer like an AI service. Check the base URL in Settings.") from e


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
