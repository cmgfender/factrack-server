"""Pluggable AI providers.

- anthropic: Claude through the official Anthropic SDK (default).
- openai: any OpenAI-compatible chat endpoint (OpenAI, OpenRouter, Ollama, LM Studio, vLLM...).
- gemini: Google Gemini through its own generateContent API.

Claude and Gemini can also search the web (find_pages), for the "Research on the web too" setting.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from typing import Protocol

import logging

import httpx

log = logging.getLogger("factrack")

DEFAULT_ANTHROPIC_MODEL = "claude-opus-5-5"
# Checked against the providers' own pages on 2026-12-05: Google retired gemini-2.5-pro on 2026-12-01 (requests now
# go to another model at its price) and OpenAI shuts gpt-5 down on 2026-12-11. The Apple TV app uses the same IDs.
DEFAULT_GEMINI_MODEL = "gemini-4-carbon"
DEFAULT_OPENAI_MODEL = "gpt-6.2-sol"
CONNECT_S = 15  # writing can take minutes, but a computer that's switched off should be noticed soon
GEMINI_API = "https://generativelanguage.googleapis.com/v1beta"


# Each provider's starting model and base URL, filled in when someone switches provider.
AI_DEFAULTS = {
    "none": ("", ""),
    "anthropic": (DEFAULT_ANTHROPIC_MODEL, ""),
    "openai": (DEFAULT_OPENAI_MODEL, "https://api.openai.com/v1"),
    "ollama": ("llama3.1:70b", ""),
    "gemini": (DEFAULT_GEMINI_MODEL, ""),
}

# Models the provider has shut down, or shuts down by 2026-12-11, and what a saved setting moves to. The replacement
# is the provider's own recommendation, except where the retired model was this server's default: that one moves to
# the new default. Sources: ai.google.dev/gemini-api/docs/changelog and developers.openai.com/api/docs/deprecations.
# Models with a later shutdown (gpt-4.1, gpt-4o: January 2027) still work and are left as the person chose them.
RETIRED_MODELS = {
    "gemini": {
        "gemini-2.5-pro": DEFAULT_GEMINI_MODEL,  # retired 2026-12-01; was this server's default
        "gemini-2.5-flash": "gemini-3.5-flash-lite",  # retired 2026-12-01
        "gemini-2.5-pro-preview-03-25": DEFAULT_GEMINI_MODEL,
        "gemini-2.5-pro-preview-05-06": DEFAULT_GEMINI_MODEL,
        "gemini-2.5-pro-preview-06-05": DEFAULT_GEMINI_MODEL,
        "gemini-2.5-flash-preview-05-20": "gemini-3.6-flash",
        "gemini-2.5-flash-preview-09-25": "gemini-3.6-flash",
        "gemini-2.5-flash-lite-preview-09-2025": "gemini-3.1-flash-lite",
        "gemini-3-pro-preview": DEFAULT_GEMINI_MODEL,
        "gemini-3.1-flash-lite-preview": "gemini-3.1-flash-lite",
        "gemini-4-argon": DEFAULT_GEMINI_MODEL,  # leaves AI Studio 2026-12-15; Google routes it to gemini-4-carbon
    },
    "openai": {
        "gpt-5": DEFAULT_OPENAI_MODEL, "gpt-5-2025-08-07": DEFAULT_OPENAI_MODEL,  # 2026-12-11; was the default
        "gpt-5-mini": "gpt-6.1-terra", "gpt-5-mini-2025-08-07": "gpt-6.1-terra",
        "gpt-5-nano": "gpt-6-luna", "gpt-5-nano-2025-08-07": "gpt-6-luna",
        "gpt-5-pro": DEFAULT_OPENAI_MODEL, "gpt-5-pro-2025-10-06": DEFAULT_OPENAI_MODEL,
        "gpt-5-chat-latest": "gpt-5.6-sol", "gpt-5.1-chat-latest": "gpt-5.6-sol",
        "gpt-5.2-chat-latest": "gpt-5.6-sol", "gpt-5.3-chat-latest": "gpt-5.6-sol",
        "gpt-5-codex": "gpt-5.6-sol", "gpt-5.1-codex": "gpt-5.6-sol", "gpt-5.1-codex-max": "gpt-5.6-sol",
        "gpt-5.1-codex-mini": "gpt-5.6-terra", "gpt-5.2-codex": "gpt-5.6-sol",
        "o3": DEFAULT_OPENAI_MODEL, "o3-pro": DEFAULT_OPENAI_MODEL, "o1": "gpt-5.6-sol", "o4-mini": "gpt-5.6-terra",
        "gpt-4-turbo": "gpt-5.6-sol", "gpt-4o-2024-05-13": "gpt-5.6-sol",
    },
}


def replacement_model(provider: str, model: str, base_url: str = "") -> str:
    """The model to use instead of {model} if its provider has retired it, else ''. OpenAI IDs only count on OpenAI's
    own address: another OpenAI-compatible service (OpenRouter, a local proxy) names and retires models its own way."""
    if provider == "openai" and "api.openai.com" not in (base_url or "api.openai.com"):
        return ""
    m = (model or "").strip()
    bare = m.removeprefix("models/") if provider == "gemini" else m
    return RETIRED_MODELS.get(provider, {}).get(bare.lower(), "")

FIND_PAGES = ("Search the web for articles about the making of {what}: interviews with the cast and crew, news "
              "stories, magazine features, reviews and official studio pages. Don't use IMDb, Wikipedia or other "
              "trivia sites. List the addresses of the most useful pages you found, one per line, nothing else.")


def ai_mismatch(s) -> str:
    """A sentence when the saved model is retired, or the model or key belongs to a different provider than the one
    chosen, else ''."""
    model, key = (s.ai_model or "").strip().lower(), (s.ai_api_key or "").strip()
    if new := replacement_model(s.ai_provider, s.ai_model, s.ai_base_url):
        return f"{s.ai_model!r} has been retired by its provider. Use {new} instead."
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
                    "Claude (Anthropic), "
                    f"or use an OpenAI model such as {DEFAULT_OPENAI_MODEL}.")
        if key.startswith("sk-ant-"):
            return ("The saved key looks like an Anthropic key, but the provider is OpenAI. Paste a key from "
                    "platform.openai.com, or switch the AI provider to Claude (Anthropic).")
    if s.ai_provider == "gemini":
        if model and not model.startswith(("gemini", "models/gemini", "gemma")):
            return (f"{s.ai_model!r} isn't a Gemini model. Use a Gemini model such as {DEFAULT_GEMINI_MODEL}.")
        if key.startswith("sk-"):
            return ("The saved key looks like an OpenAI or Anthropic key, but the AI provider is Gemini. Paste a key "
                    "from aistudio.google.com.")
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
            raise RuntimeError("The model ran out of output room; try fewer facts.")
        return "".join(b.text for b in msg.content if b.type == "text")

    def find_pages(self, what: str, avoid: tuple[str, ...] = ()) -> list[str]:
        """Addresses of web pages about {what}, from Claude's web search. [] if search isn't available here."""
        import anthropic

        client = anthropic.Anthropic(api_key=self.api_key) if self.api_key else anthropic.Anthropic()
        tool = {"type": "web_search_20260209", "name": "web_search", "max_uses": 5}
        if avoid:
            tool["blocked_domains"] = list(avoid)[:64]
        kwargs = dict(model=self.model, max_tokens=16000, tools=[tool],
                      messages=[{"role": "user", "content": FIND_PAGES.format(what=what)}])
        try:
            msg = client.messages.create(**kwargs)
            if msg.stop_reason == "pause_turn":  # the search loop hit its own limit: let it finish once
                msg = client.messages.create(**{**kwargs, "messages": kwargs["messages"] + [
                    {"role": "assistant", "content": msg.content}]})
        except (anthropic.BadRequestError, anthropic.NotFoundError, anthropic.PermissionDeniedError):
            return []  # an older model, or an account without web search: research uses Wikipedia's own links
        urls = []
        for b in msg.content:
            if b.type == "web_search_tool_result" and isinstance(b.content, list):
                urls += [r.url for r in b.content if getattr(r, "type", "") == "web_search_result"]
            elif b.type == "text":
                urls += re.findall(r"https?://[^\s)\]>\"']+", b.text)
        return urls


def _stream(messages, kwargs):
    with messages.stream(**kwargs) as stream:
        return stream.get_final_message()


def _error_of(r: httpx.Response) -> dict:
    """What a provider's error answer says, as {"message", "code" or "status" or "type"}. A gateway in front of the
    provider answers with bare text or a list: that showed "AttributeError: 'str' object has no attribute 'get'"
    in place of what went wrong (a refused key, a rate limit)."""
    try:
        body = r.json()
    except ValueError:
        return {}
    err = body.get("error") if isinstance(body, dict) else body
    if isinstance(err, dict):
        return err
    return {"message": err} if isinstance(err, str) and err else {}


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
    if isinstance(e, UnreadableReply) or type(e) is RuntimeError:  # already a sentence of our own
        return str(e)
    # (by name too: Anthropic's SDK has its own APITimeoutError and APIConnectionError)
    kind = type(e).__name__
    if "Timeout" in kind and not isinstance(e, httpx.ConnectTimeout):
        return ("The AI took too long to answer. Try again. If it runs on your own computer, a smaller model or fewer "
                "facts per title helps.")
    if isinstance(e, httpx.TransportError) or "ConnectionError" in kind:
        return ("Couldn't reach the AI, or it stopped halfway. Check that it's running and that its address in Settings "
                f"is right, then try again. ({str(e)[:200] or kind})")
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
    elif status == 408:
        hint = "The AI took too long to answer. Try again."
    elif status:
        hint = (f"The provider turned the request down (error {status}). If it does so again, pick another model in "
                "Settings.")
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
            timeout=httpx.Timeout(self.timeout, connect=CONNECT_S),
            json={
                "model": self.model,
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            },
        )
        if r.status_code == 404:
            raise RuntimeError(f"{self.base_url} has no model {self.model!r} (or no chat endpoint). "
                               "Check the model and base URL in Settings.")
        if r.status_code >= 400:
            err = _error_of(r)
            raise ProviderError(r.status_code, str(err.get("code") or err.get("type") or ""),
                                str(err.get("message") or r.reason_phrase))
        try:
            said = r.json()["choices"][0]["message"]["content"] or ""
            if not isinstance(said, str):
                raise TypeError("content isn't text")
            return said
        except (ValueError, KeyError, IndexError, TypeError) as e:  # a proxy's login page, or a server that isn't one
            raise RuntimeError(f"{self.base_url} didn't answer like an AI service. Check the base URL in Settings.") from e


@dataclass
class GeminiLLM:
    """Google Gemini through generateContent (https://ai.google.dev/api/generate-content). The key goes only to
    Google, in the x-goog-api-key header."""
    model: str = DEFAULT_GEMINI_MODEL
    api_key: str | None = None
    timeout: float = 600
    transport: httpx.BaseTransport | None = None

    def _call(self, body: dict) -> dict:
        model = self.model.removeprefix("models/")
        if not re.fullmatch(r"[A-Za-z0-9._-]+", model or ""):
            raise RuntimeError(f"{self.model!r} isn't a Gemini model name. Pick another model in Settings.")
        with httpx.Client(transport=self.transport, timeout=httpx.Timeout(self.timeout, connect=CONNECT_S)) as c:
            r = c.post(f"{GEMINI_API}/models/{model}:generateContent",
                       headers={"x-goog-api-key": self.api_key or os.environ.get("GEMINI_API_KEY", "")}, json=body)
        if r.status_code == 404:
            raise RuntimeError(f"Gemini has no model {model!r}. Pick another model in Settings.")
        if r.status_code >= 400:
            err = _error_of(r)
            raise ProviderError(r.status_code, str(err.get("status") or ""), str(err.get("message") or r.reason_phrase))
        try:
            data = r.json()
        except ValueError as e:
            raise RuntimeError("Gemini didn't answer like an AI service. Try again later.") from e
        if not isinstance(data, dict):
            raise RuntimeError("Gemini didn't answer like an AI service. Try again later.")
        return data

    @staticmethod
    def _candidate(data: dict) -> tuple[dict, list[dict]]:
        """The first answer and its parts, whatever shape the reply has."""
        found = data.get("candidates")
        cand = found[0] if isinstance(found, list) and found and isinstance(found[0], dict) else {}
        content = cand.get("content")
        parts = content.get("parts") if isinstance(content, dict) else None
        return cand, [p for p in parts if isinstance(p, dict) and isinstance(p.get("text", ""), str)] \
            if isinstance(parts, list) else []

    def complete(self, system: str, user: str) -> str:
        data = self._call({"systemInstruction": {"parts": [{"text": system}]},
                           "contents": [{"role": "user", "parts": [{"text": user}]}]})
        cand, parts = self._candidate(data)
        feedback = data.get("promptFeedback")
        reason = cand.get("finishReason") if isinstance(cand.get("finishReason"), str) else ""
        if reason in ("SAFETY", "PROHIBITED_CONTENT", "BLOCKLIST", "RECITATION") or (
                not cand and isinstance(feedback, dict) and feedback.get("blockReason")):
            raise RuntimeError("The model declined this request.")
        if reason == "MAX_TOKENS":
            raise RuntimeError("The model ran out of output room; try fewer facts.")
        return "".join(p.get("text", "") for p in parts if not p.get("thought"))

    def find_pages(self, what: str, avoid: tuple[str, ...] = ()) -> list[str]:
        """Addresses of web pages about {what}, from Gemini's Google Search grounding."""
        try:
            data = self._call({"contents": [{"role": "user", "parts": [{"text": FIND_PAGES.format(what=what)}]}],
                               "tools": [{"google_search": {}}]})
        except (ProviderError, RuntimeError):
            return []
        cand, parts = self._candidate(data)
        meta = cand.get("groundingMetadata")
        chunks = meta.get("groundingChunks") if isinstance(meta, dict) else None
        # Grounding links are Google redirects to the page; fetching follows them to the page itself.
        urls = [c["web"].get("uri") for c in chunks if isinstance(c, dict) and isinstance(c.get("web"), dict)] \
            if isinstance(chunks, list) else []
        text = "".join(p.get("text", "") for p in parts)
        return [u for u in urls if isinstance(u, str) and u] + re.findall(r"https?://[^\s)\]>\"']+", text)


def from_env(provider: str | None = None, model: str | None = None, base_url: str | None = None) -> LLM:
    provider = (provider or os.environ.get("FACTRACK_PROVIDER") or "anthropic").lower()
    model = model or os.environ.get("FACTRACK_MODEL")
    if model and (new := replacement_model("openai" if provider == "openai-compatible" else provider, model,
                                           base_url or os.environ.get("FACTRACK_BASE_URL") or "")):
        log.warning("The model %s has been retired by its provider; using %s instead. Update FACTRACK_MODEL.",
                    model, new)
        model = new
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
        if not model and provider != "ollama" and "api.openai.com" in base:
            model = DEFAULT_OPENAI_MODEL  # the same default the Settings page fills in for OpenAI
        if not model:
            raise SystemExit("Set FACTRACK_MODEL (or --model) for this provider.")
        key = os.environ.get("FACTRACK_API_KEY") or os.environ.get("OPENAI_API_KEY")
        return OpenAICompatibleLLM(model=model, base_url=base, api_key=key)
    if provider == "gemini":
        return GeminiLLM(model=model or DEFAULT_GEMINI_MODEL,
                         api_key=os.environ.get("FACTRACK_API_KEY") or os.environ.get("GEMINI_API_KEY"))
    raise SystemExit(f"Unknown provider {provider!r}. Use anthropic, gemini, openai or ollama.")


class UnreadableReply(ValueError):
    """The model answered, but not with what was asked for (words instead of the list, or a list cut short)."""

    def __init__(self):
        super().__init__("The AI's answer couldn't be read: it wasn't the list that was asked for, or it was cut "
                         "short. Try again. If it keeps happening, pick another model in Settings.")


def extract_json(text: str, name: str = ""):
    """Pull the JSON object out of a model reply. Tolerates code fences, chatter around it, the reasoning a local
    model prints first in <think> tags, a comma too many, and the list itself without its {"<name>": ...} wrapper."""
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S | re.I)
    text = re.split(r"</think>", text, flags=re.I)[-1]  # (some templates leave out the opening tag)
    fenced = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, re.S)
    whole = fenced.group(1) if fenced else text
    whole = whole[whole.find("{"):whole.rfind("}") + 1]
    reader = json.JSONDecoder(strict=False)  # a line break inside a sentence is no reason to lose the answer
    said = why = None
    try:
        said = reader.decode(whole)
        if not name or name in said:
            return said
    except (ValueError, RecursionError) as e:  # (shown as "JSONDecodeError: Expecting ',' delimiter: line 4 ...")
        why = e
    for reply in (text, re.sub(r",(\s*[}\]])", r"\1", text)):
        for start in list(re.finditer(r"[{\[]", reply))[:50]:
            try:
                found, _ = reader.raw_decode(reply, start.start())
            except (ValueError, RecursionError):
                continue
            if isinstance(found, dict) and name in found:
                return found
            if name and isinstance(found, list) and found and all(isinstance(x, dict) for x in found):
                return {name: found}
    if said is None:
        raise UnreadableReply() from why
    return said
