"""OpenAI-compatible client adapter backed by the local Antigravity CLI (``agy``).

Invokes ``agy --disable-slash-commands --input-format stream-json --output-format stream-json``
with prompts sent over stdin (no argv length limit, no prompt text in process arguments) and
returns OpenAI ChatCompletion-compatible objects (sync and async, streaming and non-streaming).
"""

from __future__ import annotations

import asyncio
import codecs
import json
import logging
import os
import selectors
import shutil
import signal
import subprocess
import tempfile
import threading
import time
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Iterator

logger = logging.getLogger(__name__)

DEFAULT_MODEL = "gemini-4-hydrogen-low"
DEFAULT_TIMEOUT_SECONDS = 60.0
_SUBPROCESS_GRACE_SECONDS = 15.0

MODEL_ALIASES: dict[str, str] = {
    "gemini": "gemini-4-hydrogen-low",
    "gemini-4-hydrogen": "gemini-4-hydrogen-low",
    "gemini-4-carbon": "gemini-4-carbon-low",
    "gemini-4-neon": "gemini-4-neon-high",
    "hydrogen": "gemini-4-hydrogen-low",
    "carbon": "gemini-4-carbon-low",
    "neon": "gemini-4-neon-high",
}

_NO_TOOL_HARNESS_PREAMBLE = (
    "You are being invoked as a stateless text-only backend model by an external agent harness. "
    "Respond directly with text only. Do NOT invoke any tools, do NOT read or write files, "
    "do NOT browse the web, and do NOT execute commands. "
    "Follow the SYSTEM INSTRUCTIONS below strictly and match any requested output format exactly."
)


def resolve_agy_command(command: str | None = None) -> str:
    """Resolve the ``agy`` binary path cleanly across shell, gateway, and service environments."""
    candidates: list[str] = []
    if command:
        candidates.append(command)
    for env_var in ("ANTIGRAVITY_CLI", "AGY_CLI"):
        val = os.getenv(env_var, "").strip()
        if val:
            candidates.append(val)
    candidates.extend(("agy", str(Path.home() / ".local" / "bin" / "agy")))

    for candidate in candidates:
        expanded = os.path.expanduser(candidate)
        if os.path.isabs(expanded) and os.path.isfile(expanded) and os.access(expanded, os.X_OK):
            return expanded
        found = shutil.which(expanded)
        if found:
            return found
    raise FileNotFoundError(
        "Antigravity CLI ('agy') was not found in PATH or ~/.local/bin/agy. "
        "Install agy or set ANTIGRAVITY_CLI to its full path."
    )


def normalize_model_id(model: str | None) -> str:
    """Normalize provider-prefixed or aliased model IDs to an ``agy --model`` identifier."""
    raw = (model or "").strip()
    if not raw:
        return DEFAULT_MODEL
    for prefix in ("antigravity/", "agy/", "antigravity-gemini/", "google/", "gemini/"):
        if raw.lower().startswith(prefix):
            raw = raw[len(prefix):].strip()
            break
    return MODEL_ALIASES.get(raw.lower(), raw or DEFAULT_MODEL)


def _flatten_content(content: Any) -> str:
    """Flatten OpenAI string or multipart message content into plain text."""
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict):
                if item.get("type") == "text" and isinstance(item.get("text"), str):
                    parts.append(item["text"])
                elif isinstance(item.get("content"), str):
                    parts.append(item["content"])
        return "\n".join(p for p in parts if p)
    return str(content)


def format_messages_for_agy(messages: list[dict[str, Any]]) -> str:
    """Convert OpenAI chat messages into a single structured prompt for ``agy`` stream-json."""
    system_parts: list[str] = []
    conversation_parts: list[str] = []

    for msg in messages or ():
        if not isinstance(msg, dict):
            continue
        role = str(msg.get("role") or "user").strip().lower()
        text = _flatten_content(msg.get("content")).strip()
        if not text:
            continue
        if role in ("system", "developer"):
            system_parts.append(text)
        else:
            label = "USER" if role == "user" else role.upper()
            conversation_parts.append(f"[{label}]\n{text}")

    blocks: list[str] = [_NO_TOOL_HARNESS_PREAMBLE]
    if system_parts:
        blocks.append("[SYSTEM INSTRUCTIONS]\n" + "\n\n".join(system_parts))
    if conversation_parts:
        blocks.append("\n\n".join(conversation_parts))
    return "\n\n".join(blocks)


def _scratch_cwd() -> str:
    """Return an empty 0700 working directory so ``agy`` has no workspace files to inspect."""
    hermes_home = Path(os.getenv("HERMES_HOME") or (Path.home() / ".hermes"))
    cwd_path = hermes_home / "cache" / "antigravity-cwd"
    try:
        cwd_path.mkdir(parents=True, exist_ok=True)
        os.chmod(cwd_path, 0o700)
        return str(cwd_path)
    except OSError:
        return tempfile.mkdtemp(prefix="agy-cwd-")


def _effective_timeout_seconds(timeout: Any) -> int:
    try:
        val = float(timeout) if timeout is not None else DEFAULT_TIMEOUT_SECONDS
    except (TypeError, ValueError):
        val = DEFAULT_TIMEOUT_SECONDS
    return max(10, min(int(round(val)), 600))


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


def _build_agy_argv(binary: str, model: str, print_timeout_s: int, extra_args: list[str] | None = None) -> list[str]:
    argv = [
        binary,
        "--model", model,
        "--disable-slash-commands",
        "--print-timeout", f"{print_timeout_s}s",
        "--input-format", "stream-json",
        "--output-format", "stream-json",
    ]
    if extra_args:
        argv.extend(extra_args)
    return argv


class _AntigravityStream:
    """Context-manageable streaming iterator yielding OpenAI ChatCompletionChunk namespaces."""

    _MAX_STDERR_BYTES = 64 * 1024

    def __init__(self, proc: subprocess.Popen[bytes], model: str, deadline: float):
        self._proc = proc
        self._model = model
        self._deadline = deadline
        self._cid = f"agy-{uuid.uuid4().hex[:12]}"
        self._closed = False
        self._stderr_chunks: list[bytes] = []
        self._stderr_thread: threading.Thread | None = None
        if self._proc.stderr is not None:
            self._stderr_thread = threading.Thread(target=self._drain_stderr, daemon=True)
            self._stderr_thread.start()

    def _drain_stderr(self) -> None:
        pipe = self._proc.stderr
        if pipe is None:
            return
        total = 0
        try:
            while True:
                chunk = pipe.read(4096)
                if not chunk:
                    break
                if total < self._MAX_STDERR_BYTES:
                    keep = chunk[: self._MAX_STDERR_BYTES - total]
                    self._stderr_chunks.append(keep)
                    total += len(keep)
        except Exception:
            pass

    def _iter_lines_with_deadline(self) -> Iterator[str]:
        """Yield decoded UTF-8 lines directly from raw stdout fd without TextIOWrapper/selector stalls."""
        stdout = self._proc.stdout
        assert stdout is not None
        fd = stdout.fileno()
        decoder = codecs.getincrementaldecoder("utf-8")("replace")
        buf = ""
        sel = selectors.DefaultSelector()
        try:
            sel.register(fd, selectors.EVENT_READ)
            while True:
                while "\n" in buf:
                    line, buf = buf.split("\n", 1)
                    yield line
                remaining = self._deadline - time.monotonic()
                if remaining <= 0:
                    self.close()
                    raise TimeoutError(f"Antigravity CLI timed out while streaming model {self._model}")
                events = sel.select(timeout=min(remaining, 0.5))
                if not events:
                    if self._proc.poll() is not None:
                        # Drain any final bytes before EOF
                        try:
                            chunk = os.read(fd, 4096)
                        except OSError:
                            chunk = b""
                        if chunk:
                            buf += decoder.decode(chunk)
                            continue
                        buf += decoder.decode(b"", final=True)
                        if buf:
                            yield buf
                        return
                    continue
                chunk = os.read(fd, 4096)
                if not chunk:
                    buf += decoder.decode(b"", final=True)
                    if buf:
                        yield buf
                    return
                buf += decoder.decode(chunk)
        finally:
            sel.close()

    def __iter__(self) -> Iterator[SimpleNamespace]:
        try:
            assert self._proc.stdout is not None
            result_usage: dict[str, Any] | None = None
            result_error: str | None = None
            emitted_any = False

            for raw_line in self._iter_lines_with_deadline():
                line = raw_line.strip()
                if not line or not line.startswith("{"):
                    continue
                try:
                    evt = json.loads(line)
                except json.JSONDecodeError:
                    continue
                etype = evt.get("event")
                if etype == "init" and evt.get("conversation_id"):
                    self._cid = f"agy-{evt['conversation_id']}"
                elif etype == "step_update":
                    step = evt.get("step_update") or {}
                    if step.get("step_type") == "agent_response":
                        delta = step.get("text_delta")
                        if isinstance(delta, str) and delta:
                            emitted_any = True
                            yield _chunk_namespace(model=self._model, cid=self._cid, content=delta)
                elif etype == "result":
                    res = evt.get("result") or {}
                    result_usage = res.get("usage")
                    status = str(res.get("status") or "").upper()
                    if status == "ERROR":
                        result_error = str(res.get("error") or "Antigravity CLI returned ERROR")
                    elif not emitted_any and isinstance(res.get("response"), str) and res["response"]:
                        emitted_any = True
                        yield _chunk_namespace(model=self._model, cid=self._cid, content=res["response"])

            try:
                rc = self._proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.close()
                raise TimeoutError(f"Antigravity CLI failed to exit cleanly for model {self._model}")
            if self._stderr_thread is not None:
                self._stderr_thread.join(timeout=2)
            stderr_text = b"".join(self._stderr_chunks).decode("utf-8", errors="replace").strip()
            if result_error:
                raise RuntimeError(f"Antigravity CLI error: {result_error}")
            if rc != 0 and not emitted_any:
                raise RuntimeError(f"Antigravity CLI exited with status {rc}: {stderr_text or 'unknown error'}")
            yield _chunk_namespace(
                model=self._model, cid=self._cid, content=None, finish_reason="stop", usage=result_usage
            )
        finally:
            self.close()

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            if self._proc.poll() is None:
                try:
                    os.killpg(self._proc.pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass
                except OSError:
                    self._proc.terminate()
                try:
                    self._proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    try:
                        os.killpg(self._proc.pid, signal.SIGKILL)
                    except OSError:
                        self._proc.kill()
                    self._proc.wait(timeout=2)
        except Exception:
            pass
        for pipe in (self._proc.stdout, self._proc.stderr, self._proc.stdin):
            if pipe is not None:
                try:
                    pipe.close()
                except Exception:
                    pass
        if self._stderr_thread is not None and self._stderr_thread.is_alive():
            self._stderr_thread.join(timeout=1)

    def __enter__(self) -> "_AntigravityStream":
        return self

    def __exit__(self, *_exc: Any) -> None:
        self.close()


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
                proc.kill()
                raise
            return _AntigravityStream(proc, model=model, deadline=time.monotonic() + hard_timeout_s)

        try:
            done = subprocess.run(
                argv,
                input=payload,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                cwd=cwd,
                timeout=hard_timeout_s,
            )
        except subprocess.TimeoutExpired as exc:
            raise TimeoutError(
                f"Antigravity CLI timed out after {hard_timeout_s:.0f}s for model {model}"
            ) from exc

        result_obj: dict[str, Any] | None = None
        delta_chunks: list[str] = []
        conversation_id: str | None = None

        for raw_line in (done.stdout or "").splitlines():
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
                err_msg = str(result_obj.get("error") or done.stderr or "Antigravity CLI error").strip()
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

        if done.returncode != 0:
            err_detail = (done.stderr or done.stdout or "unknown error").strip()
            raise RuntimeError(f"Antigravity CLI failed (exit {done.returncode}): {err_detail[:400]}")

        fallback_text = "".join(delta_chunks).strip()
        if not fallback_text:
            raise RuntimeError(f"Antigravity CLI returned no result payload for model {model}")
        return _completion_namespace(content=fallback_text, model=model, conversation_id=conversation_id)


class _AsyncAntigravityStream:
    def __init__(self, sync_stream: _AntigravityStream):
        self._sync_stream = sync_stream
        self._iter: Iterator[SimpleNamespace] | None = None

    def __aiter__(self) -> "_AsyncAntigravityStream":
        self._iter = iter(self._sync_stream)
        return self

    async def __anext__(self) -> SimpleNamespace:
        if self._iter is None:
            self._iter = iter(self._sync_stream)

        def _next_or_sentinel():
            try:
                return next(self._iter)  # type: ignore[arg-type]
            except StopIteration:
                return _STOP_SENTINEL

        item = await asyncio.to_thread(_next_or_sentinel)
        if item is _STOP_SENTINEL:
            raise StopAsyncIteration
        return item

    async def close(self) -> None:
        self._sync_stream.close()

    async def __aenter__(self) -> "_AsyncAntigravityStream":
        return self

    async def __aexit__(self, *_exc: Any) -> None:
        await self.close()


_STOP_SENTINEL = object()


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
