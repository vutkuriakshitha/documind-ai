"""The optional language model that writes answers.

DocuMind works without one. Two kinds are supported: any service with the common "chat completions"
format, such as Groq's free plan (set LLM_API_KEY), or Claude (set ANTHROPIC_API_KEY).
"""

from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
from collections.abc import Iterable, Iterator
from functools import lru_cache
from pathlib import Path

from .config import Settings, get_settings

log = logging.getLogger(__name__)


class ModelUnavailable(RuntimeError):
    """No model could answer right now, for example because the free allowance is used up."""


class ChatCompletions:
    """Models behind an OpenAI-style API. Free plans limit each model separately, so when one model
    has reached its limit the next one in the list takes over until the first is available again."""

    def __init__(self, key: str, base_url: str, models: list[str], max_tokens: int, transport=None):
        import httpx

        self.models, self.max_tokens = models, max_tokens
        self._http = httpx.Client(base_url=base_url.rstrip("/") + "/", headers={"Authorization": f"Bearer {key}"},
                                  timeout=httpx.Timeout(30, connect=8), transport=transport)
        self._resting: dict[str, float] = {}  # model -> when it can be tried again
        self._lock = threading.Lock()

    @property
    def available(self) -> bool:
        now = time.monotonic()
        return any(self._resting.get(m, 0) <= now for m in self.models)

    def _rest(self, model: str, seconds: float) -> None:
        with self._lock:
            self._resting[model] = time.monotonic() + min(max(seconds, 5), 3600)

    def stream(self, system: str, messages: list[dict]) -> Iterator[tuple[str, str]]:
        """Yield ("text", piece)... and finally ("model", name)."""
        import httpx

        for model in self.models:
            if self._resting.get(model, 0) > time.monotonic():
                continue
            started = False
            body = {"model": model, "messages": [{"role": "system", "content": system}, *messages], "stream": True, "temperature": 0.2,
                    "max_completion_tokens": self.max_tokens}
            try:
                with self._http.stream("POST", "chat/completions", json=body) as response:
                    if response.status_code != 200:
                        wait = response.headers.get("retry-after", "")
                        log.warning("Model %s answered with status %s", model, response.status_code)
                        self._rest(model, float(wait) if re.fullmatch(r"\d+(\.\d+)?", wait) else 60 if response.status_code in (429, 500, 502, 503) else 900)
                        continue
                    for text in plain_citations(_deltas(response.iter_lines())):
                        started = True
                        yield "text", text
                if not started:
                    raise ModelUnavailable("empty answer")
                yield "model", model
                return
            except (httpx.HTTPError, ModelUnavailable) as exc:
                log.warning("Model %s failed: %s", model, type(exc).__name__)
                self._rest(model, 60)
                if started:
                    raise ModelUnavailable("the answer stopped halfway") from exc
        raise ModelUnavailable("every model is busy")


def _deltas(lines: Iterable[str]) -> Iterator[str]:
    for line in lines:
        data = line.removeprefix("data:").strip()
        if not line.startswith("data:") or data == "[DONE]":
            continue
        choices = json.loads(data).get("choices") or [{}]
        text = (choices[0].get("delta") or {}).get("content")
        if text:
            yield text


def plain_citations(pieces: Iterable[str]) -> Iterator[str]:
    """Some models cite like 【1†source】. Turn that into [1], also when it arrives in several pieces."""
    held = ""
    for piece in pieces:
        held += piece
        cut = held.rfind("【")
        ready, held = (held, "") if cut < 0 or "】" in held[cut:] or len(held) - cut > 60 else (held[:cut], held[cut:])
        if ready:
            yield re.sub(r"【\D{0,8}(\d+)[^】]*】", r"[\1]", ready)
    if held:
        yield held


class Claude:
    available = True

    def __init__(self, client, model: str, effort: str, max_tokens: int):
        self.client, self.model, self.effort, self.max_tokens = client, model, effort, max_tokens

    def stream(self, system: str, messages: list[dict]) -> Iterator[tuple[str, str]]:
        with self.client.beta.messages.stream(
            model=self.model,
            max_tokens=self.max_tokens,
            system=system,
            messages=messages,
            thinking={"type": "adaptive"},
            output_config={"effort": self.effort},
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
        ) as stream:
            for text in stream.text_stream:
                yield "text", text
            final = stream.get_final_message()
        yield "model", final.model
        if final.stop_reason == "refusal":
            yield "refusal", ""


def credentials_available() -> bool:
    if os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN"):
        return True
    # A profile created by `ant auth login` is picked up by the SDK automatically.
    config_home = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
    return (config_home / "anthropic").is_dir()


@lru_cache
def _client():
    import anthropic

    return anthropic.Anthropic(max_retries=3)


def get_client():
    """The Claude client, which also describes figures. None when no credentials are configured."""
    if not get_settings().llm_enabled or not credentials_available():
        return None
    try:
        return _client()
    except Exception as exc:
        log.warning("Could not create the language model client: %s", exc)
        return None


@lru_cache
def _chat_completions(key: str, base_url: str, models: str, max_tokens: int) -> ChatCompletions:
    return ChatCompletions(key, base_url, [m.strip() for m in models.split(",") if m.strip()], max_tokens)


def get_model(settings: Settings) -> ChatCompletions | Claude | None:
    """The model that writes answers, or None to assemble them from exact passages."""
    if not settings.llm_enabled:
        return None
    if settings.llm_api_key:
        return _chat_completions(settings.llm_api_key, settings.llm_base_url, settings.llm_models, settings.llm_max_tokens)
    client = get_client()
    return Claude(client, settings.llm_model, settings.llm_effort, settings.llm_max_tokens) if client else None
