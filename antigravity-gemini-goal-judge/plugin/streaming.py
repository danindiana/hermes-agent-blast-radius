"""Streaming iterators (sync & async) for Antigravity CLI stream-json output."""

from __future__ import annotations

import asyncio
import codecs
import json
import os
import selectors
import signal
import subprocess
import threading
import time
import uuid
from types import SimpleNamespace
from typing import Any, Iterator

from .openai_compat import _chunk_namespace

_STOP_SENTINEL = object()


def _terminate_process_group(proc: subprocess.Popen[Any]) -> None:
    """Terminate and reap a subprocess started with start_new_session=True."""
    if proc.poll() is not None:
        return
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    except OSError:
        proc.terminate()
    try:
        proc.wait(timeout=3)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            proc.kill()
        proc.wait(timeout=2)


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
            _terminate_process_group(self._proc)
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
