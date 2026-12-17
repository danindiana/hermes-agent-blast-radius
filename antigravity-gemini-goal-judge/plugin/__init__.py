"""Antigravity (Google Gemini) model-provider plugin for Hermes Agent.

Wires the locally authenticated Antigravity CLI (``agy``) into Hermes as a first-class
``external_process`` model provider so ``auxiliary.goal_judge`` (``/goal``), ``/goal draft``,
and other Hermes routes can run on Google Gemini 4 models without separate API keys.
"""

from __future__ import annotations

import logging
import os
import subprocess
from pathlib import Path
from typing import Any

from providers import register_provider
from providers.base import ProviderProfile

logger = logging.getLogger(__name__)

_GEMINI_FALLBACK_MODELS: tuple[str, ...] = (
    "gemini-4-hydrogen-low",
    "gemini-4-hydrogen-medium",
    "gemini-4-hydrogen-high",
    "gemini-4-hydrogen-xhigh",
    "gemini-4-carbon-low",
    "gemini-4-carbon-medium",
    "gemini-4-carbon-high",
    "gemini-4-neon-low",
    "gemini-4-neon-medium",
    "gemini-4-neon-high",
    "gemini-4-neon-xhigh",
    "gemini-pro-orchestrator-neon",
    "gemini-pro-orchestrator",
    "gemini-pro-orchestrator-argon",
)

_GEMINI_MODEL_ALIASES: dict[str, str] = {
    "gemini": "gemini-4-hydrogen-low",
    "gemini-4-hydrogen": "gemini-4-hydrogen-low",
    "gemini-4-carbon": "gemini-4-carbon-low",
    "gemini-4-neon": "gemini-4-neon-high",
    "hydrogen": "gemini-4-hydrogen-low",
    "carbon": "gemini-4-carbon-low",
    "neon": "gemini-4-neon-high",
}


class AntigravityProfile(ProviderProfile):
    """Google Gemini models via local Antigravity CLI (``agy``)."""

    def create_client(self, **client_kwargs: Any) -> Any:
        from .client import AntigravityClient

        return AntigravityClient(
            command=client_kwargs.get("command"),
            args=client_kwargs.get("args"),
            base_url=str(client_kwargs.get("base_url") or self.base_url or "agy://local"),
            api_key=str(client_kwargs.get("api_key") or "antigravity"),
        )

    def external_auth_evidence(self) -> tuple[bool, str | None] | None:
        """Fast subprocess-free check that ``agy`` and its local config directory exist."""
        from .client import resolve_agy_command

        try:
            binary = resolve_agy_command()
        except FileNotFoundError:
            return (False, None)
        cli_dir = Path.home() / ".gemini" / "antigravity-cli"
        if cli_dir.is_dir():
            return (True, f"antigravity CLI ({binary})")
        return (True, f"command: {binary}")

    def setup_status(self, **kwargs: Any) -> dict[str, Any]:
        from .client import resolve_agy_command

        try:
            binary = resolve_agy_command()
        except FileNotFoundError as exc:
            return {
                "available": False,
                "logged_in": False,
                "detail": str(exc),
                "login_command": "agy login",
            }
        cli_dir = Path.home() / ".gemini" / "antigravity-cli"
        return {
            "available": True,
            "logged_in": cli_dir.is_dir(),
            "plan": "Antigravity CLI (Google Gemini)",
            "detail": f"Using local Antigravity CLI at {binary}",
            "login_command": "agy login",
        }

    def discover_models(self, **kwargs: Any) -> list[dict[str, Any]] | None:
        """Query ``agy models`` and expose available Google Gemini models."""
        from .client import resolve_agy_command

        try:
            binary = resolve_agy_command()
            done = subprocess.run(
                [binary, "models"],
                capture_output=True,
                text=True,
                timeout=10,
                stdin=subprocess.DEVNULL,
            )
            if done.returncode != 0:
                return None
            models: list[dict[str, Any]] = []
            for raw in done.stdout.splitlines():
                line = raw.strip()
                if not line or "\t" not in line:
                    continue
                model_id, label = line.split("\t", 1)
                model_id = model_id.strip()
                if model_id.lower().startswith("gemini"):
                    models.append({"id": model_id, "label": label.strip(), "note": "via agy"})
            return models or None
        except Exception as exc:
            logger.debug("antigravity discover_models failed: %s", exc)
            return None


antigravity = AntigravityProfile(
    name="antigravity",
    aliases=("agy", "antigravity-gemini"),
    display_name="Antigravity (Google Gemini)",
    description="Google Gemini 4 models via locally authenticated Antigravity CLI (agy)",
    signup_url="https://antigravity.google",
    auth_type="external_process",
    api_mode="chat_completions",
    base_url="agy://local",
    process_command="agy",
    process_command_env_vars=("ANTIGRAVITY_CLI", "AGY_CLI"),
    login_args=("login",),
    default_aux_model="gemini-4-hydrogen-low",
    fallback_models=_GEMINI_FALLBACK_MODELS,
    model_aliases=_GEMINI_MODEL_ALIASES,
    supports_vision=False,
    supports_model_listing=False,
    strict_client=True,
    picker_after="google-ai-ultra",
    picker_group=("google", "Google", "Google AI Ultra plan, Gemini API key, or Antigravity CLI"),
)

register_provider(antigravity)
