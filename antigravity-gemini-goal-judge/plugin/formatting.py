"""Model resolution, prompt formatting, and argv helpers for the Antigravity CLI adapter."""

from __future__ import annotations

import os
import shutil
import tempfile
from pathlib import Path
from typing import Any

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


def _build_agy_argv(
    binary: str, model: str, print_timeout_s: int, extra_args: list[str] | None = None
) -> list[str]:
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
