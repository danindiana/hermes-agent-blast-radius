"""OpenAI-compatible client adapter backed by the local Antigravity CLI (``agy``).

Invokes ``agy --disable-slash-commands --input-format stream-json --output-format stream-json``
with prompts sent over stdin (no argv length limit, no prompt text in process arguments) and
returns OpenAI ChatCompletion-compatible objects (sync and async, streaming and non-streaming).
"""

from __future__ import annotations

import asyncio
import json
import logging
import subprocess
import time
from types import SimpleNamespace
from typing import Any

from .formatting import (  # noqa: F401 - re-exported for callers/tests
    DEFAULT_MODEL,
    DEFAULT_TIMEOUT_SECONDS,
    MODEL_ALIASES,
    _SUBPROCESS_GRACE_SECONDS,
    _build_agy_argv,
    _effective_timeout_seconds,
    _scratch_cwd,
    format_messages_for_agy,
    normalize_model_id,
    resolve_agy_command,
)
from .openai_compat import _chunk_namespace, _completion_namespace, _usage_namespace  # noqa: F401
from .streaming import _AntigravityStream, _AsyncAntigravityStream, _terminate_process_group

logger = logging.getLogger(__name__)


def _run_sync_process(argv: list[str], payload: str, cwd: str, hard_timeout_s: float) -> tuple[int, str, str]:
    """Run ``agy`` in its own session so child trees are reaped cleanly on timeout."""
    proc = subprocess.Popen(
        argv,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        cwd=cwd,
        start_new_session=True,
    )
    try:
        stdout, stderr = proc.communicate(input=payload, timeout=hard_timeout_s)
        return proc.returncode, stdout or "", stderr or ""
    except subprocess.TimeoutExpired as exc:
        _terminate_process_group(proc)
        raise TimeoutError(f"Antigravity CLI timed out after {hard_timeout_s:.0f}s") from exc


class _AntigravityCompletions:
    def __init__(self, parent: "AntigravityClient"):
        self._parent = parent

    def create(self, **kwargs: Any) -> Any:
        messages = kwargs.get("messages") or []
        model = normalize_model_id(kwargs.get("model"))
        stream = bool(kwargs.get("stream", False))
        print_timeout_s = _effective_timeout_seconds(kwargs.get("timeout"))
        hard_timeout_s = print_timeout_s + _SUBPROCESS_GRACE_SECONDS

        binary = resolve_agy_command(self._parent.command)
        argv = _build_agy_argv(binary, model, print_timeout_s, self._parent.extra_args)
        prompt = format_messages_for_agy(messages)
        payload = json.dumps({"event": "user", "message": {"content": prompt}}, ensure_ascii=False) + "\n"
        cwd = _scratch_cwd()

        if stream:
            proc = subprocess.Popen(
                argv,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                bufsize=0,
                cwd=cwd,
                start_new_session=True,
            )
            assert proc.stdin is not None
            try:
                proc.stdin.write(payload.encode("utf-8"))
                proc.stdin.close()
            except Exception:
                _terminate_process_group(proc)
                raise
            return _AntigravityStream(proc, model=model, deadline=time.monotonic() + hard_timeout_s)

        try:
            rc, stdout, stderr = _run_sync_process(argv, payload, cwd, hard_timeout_s)
        except TimeoutError as exc:
            raise TimeoutError(f"Antigravity CLI timed out after {hard_timeout_s:.0f}s for model {model}") from exc

        result_obj: dict[str, Any] | None = None
        delta_chunks: list[str] = []
        conversation_id: str | None = None

        for raw_line in stdout.splitlines():
            line = raw_line.strip()
            if not line or not line.startswith("{"):
                continue
            try:
                evt = json.loads(line)
            except json.JSONDecodeError:
                continue
            etype = evt.get("event")
            if etype == "init" and evt.get("conversation_id"):
                conversation_id = str(evt["conversation_id"])
            elif etype == "step_update":
                step = evt.get("step_update") or {}
                if step.get("step_type") == "agent_response" and isinstance(step.get("text_delta"), str):
                    delta_chunks.append(step["text_delta"])
            elif etype == "result":
                result_obj = evt.get("result") or {}
                if result_obj.get("conversation_id"):
                    conversation_id = str(result_obj["conversation_id"])

        if result_obj is not None:
            status = str(result_obj.get("status") or "").upper()
            if status == "ERROR":
                err_msg = str(result_obj.get("error") or stderr or "Antigravity CLI error").strip()[:400]
                raise RuntimeError(f"Antigravity CLI error ({model}): {err_msg}")
            response_text = result_obj.get("response")
            if not isinstance(response_text, str) or not response_text:
                response_text = "".join(delta_chunks)
            return _completion_namespace(
                content=response_text.strip(),
                model=model,
                conversation_id=conversation_id,
                usage=result_obj.get("usage"),
                finish_reason="stop",
            )

        if rc != 0:
            err_detail = (stderr or stdout or "unknown error").strip()
            raise RuntimeError(f"Antigravity CLI failed (exit {rc}): {err_detail[:400]}")

        fallback_text = "".join(delta_chunks).strip()
        if not fallback_text:
            raise RuntimeError(f"Antigravity CLI returned no result payload for model {model}")
        return _completion_namespace(content=fallback_text, model=model, conversation_id=conversation_id)


class _AsyncAntigravityCompletions:
    def __init__(self, sync_client: "AntigravityClient"):
        self._sync_client = sync_client

    async def create(self, **kwargs: Any) -> Any:
        if kwargs.get("stream"):
            sync_stream = await asyncio.to_thread(self._sync_client.chat.completions.create, **kwargs)
            return _AsyncAntigravityStream(sync_stream)
        return await asyncio.to_thread(self._sync_client.chat.completions.create, **kwargs)


class AsyncAntigravityClient:
    """Async counterpart registered via ``AntigravityClient.HERMES_ASYNC_CLIENT``."""

    def __init__(self, sync_client: "AntigravityClient"):
        self._sync_client = sync_client
        self.base_url = sync_client.base_url
        self.api_key = sync_client.api_key
        self.chat = SimpleNamespace(completions=_AsyncAntigravityCompletions(sync_client))

    async def close(self) -> None:
        self._sync_client.close()


class AntigravityClient:
    """Synchronous OpenAI-compatible client dispatching through local ``agy`` CLI."""

    HERMES_ASYNC_CLIENT = AsyncAntigravityClient

    def __init__(
        self,
        *,
        command: str | None = None,
        args: list[str] | None = None,
        base_url: str = "agy://local",
        api_key: str = "antigravity",
        **_ignored: Any,
    ):
        self.command = command
        self.extra_args = list(args or ())
        self.base_url = base_url or "agy://local"
        self.api_key = api_key or "antigravity"
        self.chat = SimpleNamespace(completions=_AntigravityCompletions(self))

    def close(self) -> None:
        pass
