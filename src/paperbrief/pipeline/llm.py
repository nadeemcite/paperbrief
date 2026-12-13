"""Model calls. OpenAI SDK, Chat Completions format only (never Ollama's native API).

Reasoning models spend many tokens thinking before they answer, so `max_tokens` is generous
(`PAPERBRIEF_MAX_TOKENS`, default 16000). Every call is counted (calls, tokens, seconds) so the
job record can show what a paper cost. Failure messages are safe to show to a user: they never
contain the API key, the base URL or response bodies.
"""

from __future__ import annotations

import json
import re
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Protocol

from paperbrief.config import Settings


class LLMError(RuntimeError):
    """A model call failed. `str(exc)` is plain words and safe to show."""


class LLMTruncated(LLMError):
    """The model hit `max_tokens` before it answered. A bigger budget can fix it."""


class ModelOutputError(LLMError):
    """The model answered, but not with usable JSON of the expected shape."""


@dataclass
class StageUsage:
    calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    seconds: float = 0.0


@dataclass
class UsageMeter:
    """Thread-safe usage totals, overall and per pipeline stage."""

    total: StageUsage = field(default_factory=StageUsage)
    by_stage: dict[str, StageUsage] = field(default_factory=dict)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def add(self, stage: str, prompt: int, completion: int, seconds: float) -> None:
        with self._lock:
            for bucket in (self.total, self.by_stage.setdefault(stage, StageUsage())):
                bucket.calls += 1
                bucket.prompt_tokens += prompt
                bucket.completion_tokens += completion
                bucket.seconds += seconds

    def to_dict(self) -> dict[str, Any]:
        def one(u: StageUsage) -> dict[str, Any]:
            return {
                "calls": u.calls,
                "prompt_tokens": u.prompt_tokens,
                "completion_tokens": u.completion_tokens,
                "seconds": round(u.seconds, 1),
            }

        return {**one(self.total), "by_stage": {k: one(v) for k, v in self.by_stage.items()}}


class LLM(Protocol):
    """What the pipeline needs. The real client and the test fake both provide this."""

    usage: UsageMeter

    def complete(
        self, *, model: str, system: str, user: str, stage: str, max_tokens: int | None = None
    ) -> str: ...


class OpenAIChat:
    """Chat Completions through the `openai` SDK, pointed at `PAPERBRIEF_BASE_URL`."""

    def __init__(self, settings: Settings, usage: UsageMeter | None = None) -> None:
        from openai import OpenAI

        if settings.api_key is None:
            raise LLMError("The language model is not configured.")
        self.settings = settings
        self.usage = usage or UsageMeter()
        self.client = OpenAI(
            base_url=settings.base_url,
            api_key=settings.api_key.get_secret_value(),
            timeout=settings.llm_timeout,
            max_retries=2,
        )

    def complete(
        self, *, model: str, system: str, user: str, stage: str, max_tokens: int | None = None
    ) -> str:
        started = time.monotonic()
        try:
            reply = self.client.chat.completions.create(
                model=model,
                messages=[
                    {"role": "system", "content": system},
                    {"role": "user", "content": user},
                ],
                max_tokens=max_tokens or self.settings.max_tokens,
            )
        except Exception as exc:  # network, auth, rate limit: never leak details
            raise LLMError(
                "The language model did not answer. Please try again in a few minutes."
            ) from _scrub(exc)
        seconds = time.monotonic() - started
        usage = getattr(reply, "usage", None)
        self.usage.add(
            stage,
            int(getattr(usage, "prompt_tokens", 0) or 0),
            int(getattr(usage, "completion_tokens", 0) or 0),
            seconds,
        )
        choice = reply.choices[0]
        text = (choice.message.content or "").strip()
        if not text:
            if choice.finish_reason == "length":
                raise LLMTruncated("The language model ran out of room before it finished.")
            raise LLMError("The language model returned an empty answer.")
        return text


def _scrub(exc: Exception) -> Exception:
    """Keep only the exception type name, so no URL, header or key can end up in a log."""
    return RuntimeError(type(exc).__name__)


# ---------------------------------------------------------------------------- JSON helpers

_FENCE = re.compile(r"^```[a-zA-Z]*\s*|\s*```$")


def parse_json(text: str) -> Any:
    """Parse a JSON object or array out of a model answer (tolerates code fences and chatter)."""
    cleaned = _FENCE.sub("", text.strip()).strip()
    try:
        return json.loads(cleaned)
    except ValueError:
        pass
    for open_ch, close_ch in (("{", "}"), ("[", "]")):
        start, end = cleaned.find(open_ch), cleaned.rfind(close_ch)
        if 0 <= start < end:
            try:
                return json.loads(cleaned[start : end + 1])
            except ValueError:
                continue
    raise ModelOutputError("The language model did not return usable data.")


def merge_usage(old: dict[str, Any] | None, new: dict[str, Any]) -> dict[str, Any]:
    """Add two usage dicts (from `UsageMeter.to_dict`), for a job that was resumed."""
    if not old:
        return new
    keys = ("calls", "prompt_tokens", "completion_tokens", "seconds")
    out: dict[str, Any] = {k: round(old.get(k, 0) + new.get(k, 0), 1) for k in keys}
    stages: dict[str, dict[str, Any]] = {}
    for name in {*old.get("by_stage", {}), *new.get("by_stage", {})}:
        a, b = old.get("by_stage", {}).get(name, {}), new.get("by_stage", {}).get(name, {})
        stages[name] = {k: round(a.get(k, 0) + b.get(k, 0), 1) for k in keys}
    out["by_stage"] = stages
    return out
