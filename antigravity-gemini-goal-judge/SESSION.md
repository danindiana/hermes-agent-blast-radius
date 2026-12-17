# Session Architecture & Design Log — Antigravity Gemini `/goal` Wiring (`calisota`)

- **Date:** `2026-12-17 03:01–03:11 CST`
- **Unix Timestamp:** `1797498521`
- **Hermes Home:** `/home/smduck/.hermes`
- **Hermes Core Checkout:** `/home/smduck/.hermes/hermes-agent` (`v1.0.6`, commit `bfc3c81caa`)
- **Antigravity CLI:** `/home/smduck/.local/bin/agy`

---

## 1. Root Findings on Current `/goal` Routing

Inspection of `/home/smduck/.hermes/config.yaml` and the Hermes `/goal` pipeline (`hermes_cli/goal_command.py`, `hermes_cli/goals/manager.py`, `gateway/slash_commands_goals.py`, `tui_gateway/methods_tools.py`, `agent/auxiliary_client.py`) confirmed:

1. **Main session model:** Local Ollama (`model.default: nanbeige4.3:33b-256k`, `provider: custom`, `http://localhost:11434/v1`).
2. **`/goal` judge & contract drafter (`auxiliary.goal_judge`):** Previously pinned to:
   ```yaml
   auxiliary:
     goal_judge:
       provider: anthropic
       model: claude-haiku-4-5-20251001
   ```
   Every `/goal` turn across **all** Hermes surfaces (Classic CLI, TUI, Desktop, Messaging Gateway, and Kanban `--goal` cards) calls `hermes_cli/goals/manager.py::judge_goal()` -> `agent/auxiliary_client.py::call_llm(task="goal_judge", ...)`, and `/goal draft` calls `draft_contract()` -> `call_llm(task="goal_judge", ...)`.
3. **Why Hermes's built-in `google` plugin could not be used directly without interactive login:**
   - `hermes auth status google-ai-ultra` reported `logged out` (`~/.hermes/auth.json` had `providers: []`).
   - `~/.hermes/.env` had no `GEMINI_API_KEY` or `GOOGLE_API_KEY`.
   - Meanwhile, `/home/smduck/.local/bin/agy` (Google Antigravity CLI) was already installed and authenticated on `calisota` with live access to Google Gemini 4 models (`gemini-4-hydrogen-*`, `gemini-4-carbon-*`, `gemini-4-neon-*`, `gemini-pro-orchestrator-*`).

---

## 2. Why a Native `external_process` Model-Provider Plugin Was Chosen

Hermes's provider registry (`providers/__init__.py`) natively discovers user plugins in `$HERMES_HOME/plugins/model-providers/<name>/` and mirrors them into `hermes_cli.auth.PROVIDER_REGISTRY`. For `auth_type="external_process"` profiles:

- `agent/auxiliary_client.py::_resolve_external_process_branch()` resolves the CLI binary, calls `profile.create_client(...)`, and routes `call_llm()` / `async_call_llm()` directly through the returned OpenAI-compatible client object.
- **Zero core repo edits:** `git status` in `/home/smduck/.hermes/hermes-agent` stays completely clean, so `hermes update` (`non_interactive_local_changes: stash`) will never overwrite or break the integration.
- **Zero extra daemons or open ports:** No localhost HTTP proxy server to manage, secure, or keep alive.
- **Sync, Async, and Streaming Support:** `AntigravityClient` implements `.chat.completions.create(..., stream=False|True)` and exposes `HERMES_ASYNC_CLIENT = AsyncAntigravityClient` (checked directly by `agent/auxiliary_client.py::_to_async_client()`).

---

## 3. Transport & Safety Design (`client.py`)

Each inference call spawns `/home/smduck/.local/bin/agy` with:
```text
agy --model <model> --disable-slash-commands --print-timeout <N>s \
    --input-format stream-json --output-format stream-json
```

Key guardrails implemented:
1. **Stdin NDJSON transport (`stream-json`):** Prompts are sent as `{"event":"user","message":{"content":"..."}}` on `stdin` — avoiding OS `ARG_MAX` limits and keeping prompt text out of `ps aux`.
2. **Empty isolated working directory (`~/.hermes/cache/antigravity-cwd`, mode `0700`):** Prevents `agy` from seeing or indexing workspace files during stateless judge calls.
3. **No-tool preamble + `--disable-slash-commands`:** Instructs the model to answer directly as a stateless text-only backend with zero tool calls, and disables slash/skill expansion.
4. **Bounded timeouts & cleanup:** Passes `--print-timeout <N>s` plus a `+15s` subprocess hard timeout; streaming iterators terminate/kill the child process cleanly in `finally` if closed early.
5. **Model selection (`gemini-4-hydrogen-low`):** Live benchmarks on `calisota` showed `gemini-4-hydrogen-low` completing strict JSON judge calls in **~1.0s** (vs `~1.6–1.9s` for `gemini-4-carbon-low`) with accurate `continue`, `done`, `needs_user`, and 5-field `GoalContract` outputs. Any Gemini 4 model exposed by `agy models` can be substituted in `config.yaml` at any time.
