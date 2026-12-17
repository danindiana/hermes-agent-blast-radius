# Hermes `/goal` Redirection to Google Gemini via Antigravity (`agy`) — `calisota`

- **Session Folder:** `calisota_1797498521_antigravity-gemini-goal-judge_20261217`
- **Host:** `calisota` (`Ubuntu 24.04.5 LTS`, Hermes Agent `v1.0.6`, Python `3.14.9`)
- **Timestamp:** `2026-12-17 03:08:41 CST` (Unix `1797498521`)
- **Backup Created:** `/home/smduck/.hermes/config.yaml.bak-1797498521` (`0600`)
- **Final State:** **LIVE & VERIFIED** — Wired the local Antigravity CLI (`/home/smduck/.local/bin/agy`) into Hermes as a native `external_process` model-provider plugin (`antigravity`) with **zero edits to `hermes-agent` core**, and redirected `auxiliary.goal_judge` from `anthropic / claude-haiku-4-5-20251001` to **`antigravity / gemini-4-hydrogen-low`** (Google Gemini 4). All 9 end-to-end tests, `hermes plugins validate`, and `hermes-gateway.service` restart passed cleanly.

---

## What Changed

| Component | Before | After |
|---|---|---|
| **Hermes Provider Plugin** | None for `agy` (`google-ai-ultra` logged out; no `GEMINI_API_KEY` in `~/.hermes/.env`) | `/home/smduck/.hermes/plugins/model-providers/antigravity/` (`plugin.yaml`, `__init__.py`, `client.py`) — native `external_process` `ProviderProfile` (`aliases: agy, antigravity-gemini`) |
| **`/goal` Judge & `/goal draft`** (`auxiliary.goal_judge`) | `provider: anthropic`<br>`model: claude-haiku-4-5-20251001` | **`provider: antigravity`**<br>**`model: gemini-4-hydrogen-low`** (Google Gemini 4 via `agy`) |
| **`hermes-agent` Core Repo** | Clean (`v1.0.6`) | Clean (`0` modified files — fully survives `hermes update`) |
| **`hermes-gateway.service`** | Running | Restarted & healthy (`active (running)`, `0` errors) |

---

## Diagrams

![goal routing before and after](../diagrams/21_addendum_antigravity_gemini_goal_judge/01_goal_routing_before_after.svg)
![plugin transport and safety](../diagrams/21_addendum_antigravity_gemini_goal_judge/02_plugin_transport_and_safety.svg)
![antigravity verification matrix](../diagrams/21_addendum_antigravity_gemini_goal_judge/03_verification_matrix.svg)

---

## Documents in This Session

| File | Contents |
|---|---|
| [README.md](README.md) | Executive summary, before/after state, and session index |
| [SESSION.md](SESSION.md) | Architecture & design analysis: how Hermes `/goal` invokes `auxiliary.goal_judge`, why `external_process` + `stream-json` over `stdin` was chosen, safety guardrails, and model options |
| [EXECUTION_LOG.md](EXECUTION_LOG.md) | Exact files installed, config diff & backup, full 14-point verification log (`judge_goal`, `draft_contract`, streaming, async, Kanban, `hermes plugins validate`, gateway restart), optional switches, and rollback commands |
| [plugin/](plugin/) | Native Hermes `model-provider` plugin (`plugin.yaml`, `__init__.py`, `client.py`) — copy to `~/.hermes/plugins/model-providers/antigravity/` |
| [config-snippet.yaml](config-snippet.yaml) | Minimal `~/.hermes/config.yaml` snippet routing `auxiliary.goal_judge` to `antigravity / gemini-4-hydrogen-low` |

---

## Optional Follow-Up Switches (Left Untouched)

- **`auxiliary.title_generation`** in `/home/smduck/.hermes/config.yaml` is still `anthropic / claude-haiku-4-5-20251001`.
- **`delegation`** in `/home/smduck/.hermes/config.yaml` is still `anthropic / claude-sonnet-4-6` (currently disabled via `agent.disabled_toolsets`).
- Either can now be switched to `provider: antigravity` (e.g., `gemini-4-hydrogen-low`, `gemini-4-carbon-low`, or `gemini-4-neon-high`) with a 2-line `config.yaml` edit whenever desired.
