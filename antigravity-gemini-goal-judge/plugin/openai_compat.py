"""OpenAI ChatCompletion and ChatCompletionChunk namespace builders."""

from __future__ import annotations

import time
import uuid
from types import SimpleNamespace
from typing import Any


def _usage_namespace(usage_dict: dict[str, Any] | None) -> SimpleNamespace:
    u = usage_dict if isinstance(usage_dict, dict) else {}
    prompt_tokens = int(u.get("input_tokens") or 0)
    completion_tokens = int(u.get("output_tokens") or 0)
    total_tokens = int(u.get("total_tokens") or (prompt_tokens + completion_tokens))
    return SimpleNamespace(
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        total_tokens=total_tokens,
    )


def _completion_namespace(
    *,
    content: str,
    model: str,
    conversation_id: str | None = None,
    usage: dict[str, Any] | None = None,
    finish_reason: str = "stop",
) -> SimpleNamespace:
    cid = f"agy-{conversation_id}" if conversation_id else f"agy-{uuid.uuid4().hex[:12]}"
    message = SimpleNamespace(
        role="assistant",
        content=content,
        tool_calls=None,
        reasoning_content=None,
    )
    choice = SimpleNamespace(
        index=0,
        message=message,
        finish_reason=finish_reason,
        logprobs=None,
    )
    return SimpleNamespace(
        id=cid,
        object="chat.completion",
        created=int(time.time()),
        model=model,
        choices=[choice],
        usage=_usage_namespace(usage),
    )


def _chunk_namespace(
    *,
    model: str,
    cid: str,
    content: str | None = None,
    finish_reason: str | None = None,
    usage: dict[str, Any] | None = None,
) -> SimpleNamespace:
    delta = SimpleNamespace(role="assistant", content=content)
    choice = SimpleNamespace(index=0, delta=delta, finish_reason=finish_reason, logprobs=None)
    return SimpleNamespace(
        id=cid,
        object="chat.completion.chunk",
        created=int(time.time()),
        model=model,
        choices=[choice],
        usage=_usage_namespace(usage) if usage is not None else None,
    )
