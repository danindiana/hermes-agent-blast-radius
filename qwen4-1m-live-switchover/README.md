# Addendum 20 — Live `qwen4:1m` Switchover, `/model` Picker Visibility, and Breaking Past the 412K Wall

<p align="center">
  <img alt="breakthrough" src="https://img.shields.io/badge/verified%20live-429%2C450%20%2F%201%2C048%2C576%20tokens-2e8b57">
  <img alt="upstream-issue" src="https://img.shields.io/badge/upstream%20issue-NousResearch%2Fhermes--agent%23169436-8b5cf6">
  <img alt="upstream-pr" src="https://img.shields.io/badge/upstream%20PR-NousResearch%2Fhermes--agent%23169437-39d0ff">
  <img alt="diagrams" src="https://img.shields.io/badge/diagrams-4%20%C3%97%202%20formats-orange">
</p>

> **Companion to [Addendum 19 (`qwen4-400k-context-wall`)](../qwen4-400k-context-wall/README.md):** Creating `qwen4:1m` and filing upstream Issue [#169436](https://github.com/NousResearch/hermes-agent/issues/169436) / PR [#169437](https://github.com/NousResearch/hermes-agent/pull/169437) was only half the battle. Actually migrating a **live, 400K+-token resumed Hermes session** onto `qwen4:1m` exposed four practical operational gotchas — every one of which we hit, diagnosed live, and verified through the actual **429,450-token breakthrough** past the old 412,160-token wall.

---

## Table of Contents

1. [Gotcha 1 — Resumed Sessions Stay Pinned to Their Persisted `state.db` Model](#1-gotcha-1--resumed-sessions-stay-pinned-to-their-persisted-statedb-model)
2. [Gotcha 2 — Why `qwen4:1m` Appeared Missing in `/model` (Two-Level Picker UX & Cache)](#2-gotcha-2--why-qwen41m-appeared-missing-in-model-two-level-picker-ux--cache)
3. [Gotcha 3 — `hermes update` vs. Unmerged Local Patches (`detect_code_skew`)](#3-gotcha-3--hermes-update-vs-unmerged-local-patches-detect_code_skew)
4. [Gotcha 4 — Live Breakthrough at 429,450 Tokens & Cold-Prefill Watchdog Math](#4-gotcha-4--live-breakthrough-at-429450-tokens--cold-prefill-watchdog-math)
5. [Operational Checklist for Switching Live Long-Context Sessions](#5-operational-checklist-for-switching-live-long-context-sessions)

---

## 1. Gotcha 1 — Resumed Sessions Stay Pinned to Their Persisted `state.db` Model

![Why resuming still hit the 412K wall twice](../diagrams/20_addendum_qwen4_1m_switchover/01_resume_switchover_gotchas.svg)

Creating `qwen4:1m` in Ollama does **not** automatically migrate an existing Hermes session whose `sessions.model` column in `~/.hermes/state.db` is still `"qwen4:latest"`. We hit the old `412,160` ceiling **twice more** before explicitly switching the session model:

| Time (CST) | Event | Live Telemetry |
|---|---|---|
| `14:08:42` | `qwen4:1m` created & verified | `n_ctx = 1,048,576`, `100% GPU` (`GPU0 14,331 MiB`, `GPU1 5,777 MiB`) |
| `14:09:04` | Stale gateway `bg-review` retry fired | Pre-restart gateway (`PID 2345`) retried `qwen4:latest` (`412K`), evicting `qwen4:1m` |
| `14:13:08` | Session resumed (pre-restart) | `task 391`: `n_ctx_slot = 412,160`, `task.n_tokens = 402,714` |
| `14:23:47` | **Wall Hit #1** | `402,714 + 9,387 gen = 412,101 / 412,160` (59 tokens from ceiling) |
| `14:27:21` | `hermes update` (`0d1146454c`) + resume | Fresh gateway (`PID 2301898`) & CLI (`PID 2303494`) picked up `max_turns: 200`, but `state.db` still resumed `qwen4:latest` |
| `14:29:24` | **Wall Hit #2** (`task 5664`) | Two `read_file` calls pushed Call #4 past `412,160` → truncated to `411,318`, erased all 7 checkpoints (`402201..409987`), started a 7.5-minute cold re-prefill |
| `14:30:28` | User interrupted `task 5664` | Clean abort at `56,320` tokens (`1m0s`) |
| **`14:33:44`** | **`/model qwen4:1m` switched live** | **`n_ctx_slot = 1,048,576`, `task.n_tokens = 429,450` — ZERO truncation!** |

---

## 2. Gotcha 2 — Why `qwen4:1m` Appeared Missing in `/model` (Two-Level Picker UX & Cache)

![Model picker visibility path](../diagrams/20_addendum_qwen4_1m_switchover/02_model_picker_visibility.svg)

After creating `qwen4:1m`, checking every layer of the discovery chain proved `qwen4:1m` was actually **entry #1 (`index 0`)** everywhere:

- `ollama list`: `qwen4:1m` (`b1cdd6564783`, `36 GB`, shares blobs with `qwen4:latest`)
- `GET http://localhost:11434/v1/models`: `['qwen4:1m', 'qwen4:latest', 'qwen3.5:4b', ...]`
- `~/.hermes/provider_models_cache.json` (refreshed at `14:27:48` on gateway startup): `['qwen4:1m', 'qwen4:latest', ...]`
- `hermes_cli.inventory.build_model_options_payload()` (powers the TUI `model.options` RPC for both `explicit_only=False` and `explicit_only=True`):
  ```text
  slug=custom name=Custom endpoint total=46 first5=['qwen4:1m', 'qwen4:latest', 'qwen3.5:4b', 'qwen3.5:2b', 'qwen3.5:0.8b']
  ```

### Why It Looked Like Only `qwen4:latest` Was Available
1. **Two-level `/model` picker UX:** On Level 1 (provider selection), the **Custom endpoint** row displays only the *currently active* model (`qwen4:latest`). You must drill into **Custom endpoint** to see all 46 Ollama models (`qwen4:1m` sits right at `#1` above `qwen4:latest`).
2. **Stale cache prior to gateway refresh:** If you create a new Ollama tag while Hermes is already running, `~/.hermes/provider_models_cache.json` won't list the new tag until the gateway refreshes `/v1/models` — though **typing `/model qwen4:1m` directly** validates live against `/v1/models` and bypasses picker friction altogether.
3. **Zero-friction alternative:** If you want *every* existing `qwen4:latest` session to inherit `1,048,576` context automatically (without touching global `OLLAMA_CONTEXT_LENGTH`), re-tag locally with:
   ```bash
   ollama cp qwen4:1m qwen4:latest
   ```

---

## 3. Gotcha 3 — `hermes update` vs. Unmerged Local Patches (`detect_code_skew`)

![Upstream filing and hermes update lifecycle](../diagrams/20_addendum_qwen4_1m_switchover/04_upstream_and_update_lifecycle.svg)

1. **Upstream filing (`14:15 CST`):**
   - Bug report filed as **[NousResearch/hermes-agent#169436](https://github.com/NousResearch/hermes-agent/issues/169436)**
   - Companion PR opened as **[NousResearch/hermes-agent#169437](https://github.com/NousResearch/hermes-agent/pull/169437)** (`danindiana:fix/ollama-serving-context-length` → `NousResearch:main`, 51/51 metadata & Ollama unit tests passing, hardened with `math.isfinite()`).
2. **`hermes update` behavior (`14:27 CST` → `0d1146454c`):**
   - Because `config.yaml` sets `updates.non_interactive_local_changes: stash`, running `hermes update` cleanly resets `~/.hermes/hermes-agent` to upstream HEAD, reverting any local unmerged `.py` edits until PR `#169437` merges.
   - Meanwhile, **`~/.hermes/config.yaml` (`max_turns: 200`), Ollama's `qwen4:1m` Modelfile, and `OLLAMA_KV_CACHE_TYPE=q4_0` all survive `hermes update` untouched.**
   - Even pre-merge, `qwen4:1m` resolves to `1,048,576` in Hermes because `qwen4exp.context_length` (`1,048,576`) matches `PARAMETER num_ctx 1048576`.
3. **Never hot-edit `.py` files while the gateway is live:** `tui_gateway/methods_complete.py:310` runs `detect_code_skew()` on `model.options` — if on-disk git revision differs from the gateway's boot revision, `/model` returns error `5098` until `hermes gateway restart`.

---

## 4. Gotcha 4 — Live Breakthrough at 429,450 Tokens & Cold-Prefill Watchdog Math

![Live breakthrough past 412K tokens](../diagrams/20_addendum_qwen4_1m_switchover/03_live_429k_breakthrough.svg)

At **`14:33:44 CST`**, after switching the live session via `/model qwen4:1m`, Ollama loaded `qwen4:1m` and accepted the entire **`429,450`-token** prompt — **`+17,290` tokens past the old `412,160` ceiling** — with zero truncation:

```text
Dec 13 14:33:43 calisota ollama[1947370]: llama_context: n_ctx     = 1048576
Dec 13 14:33:43 calisota ollama[1947370]: llama_context: n_ctx_seq = 1048576
Dec 13 14:33:43 calisota ollama[1947370]: llama_kv_cache: CUDA1 KV buffer size = 2048.00 MiB (f16 draft)
Dec 13 14:33:43 calisota ollama[1947370]: llama_kv_cache: CUDA1 KV buffer size =  512.00 MiB (f16 draft idx)
Dec 13 14:33:43 calisota ollama[1947370]: srv  load_model: initializing, n_slots = 1, n_ctx_slot = 1048576
Dec 13 14:33:44 calisota ollama[1947370]: slot operator(): id 0 | task 0 | new prompt, n_ctx_slot = 1048576, n_keep = 4, task.n_tokens = 429450
Dec 13 14:34:16 calisota ollama[1947370]: slot print_timing: id 0 | task 0 | prompt processing, n_tokens = 13824, progress = 0.03, t = 32.05 s / 431.36 tokens per second
```

### Live GPU Telemetry During 429K Prefill on `qwen4:1m`

| Metric | Old `qwen4:latest` (`412K`) | New `qwen4:1m` (`1,048,576`) |
|---|---|---|
| **Context Slot (`n_ctx_slot`)** | `412,160` (hard wall) | **`1,048,576`** (`41.0%` used, `619,126` tokens free) |
| **Prompt Accepted** | Truncated at `412,160` | **`429,450`** tokens (`+17,290` past old wall, 0 truncation) |
| **GPU 0 (`RTX 4080 SUPER`)** | `15,444 / 16,376 MiB` (`52°C`) | **`14,331 / 16,376 MiB`** (`53°C`, `2,045 MiB` free) |
| **GPU 1 (`RTX 5070`)** | `8,507 / 12,227 MiB` (`51°C`) | **`5,791 / 12,227 MiB`** (`49°C`, `6,436 MiB` free) |
| **CPU KV Cache Spill** | `0 MiB` | **`0 MiB`** (100% GPU KV) |
| **One-Time Cold Prefill Rate** | `~879 tok/s` (19 MoE on GPU) | **`~431 tok/s`** (more MoE in 188 GiB RAM to fit 1M KV on GPU) |

### Important Watchdog Caveat: `agent.local_stream_stale_timeout` (Default `900s`)
At `~431 tok/s`, a one-time cold prefill of `429,450` tokens takes **`~995 seconds` (`16m 35s`)** — slightly over Hermes's default local streaming TTFB watchdog (`agent.local_stream_stale_timeout: 900`, `15m 00s` in `hermes_cli/config_defaults.py:259`):
- **Self-healing even if 900s trips:** By second `900`, `llama-server` has already evaluated and checkpointed **`~388,000` tokens (~90%)** of the prompt in slot 0. Hermes's automatic retry immediately restores the `~388K` checkpoint and prefills only the remaining `~41K` tokens in **`~95 seconds`**.
- **Clean permanent prevention:** Add `local_stream_stale_timeout: 1800` under `agent:` in `~/.hermes/config.yaml` if you routinely cold-load `400K–800K`-token sessions on hybrid CPU/GPU MoE models.
- Once the initial cold prefill completes, every subsequent append-only turn reuses **98–100% of the KV cache** (`1–15s` prompt eval) all the way up to `1,048,576` tokens!

---

## 5. Operational Checklist for Switching Live Long-Context Sessions

1. Verify `qwen4:1m` exists (`ollama list`) and Ollama has `OLLAMA_KV_CACHE_TYPE=q4_0`.
2. In Hermes CLI, explicitly switch the resumed session via `/model qwen4:1m` (don't assume `hermes --resume` switches off `qwen4:latest`).
3. Verify `ollama ps` shows `qwen4:1m` with `CONTEXT = 1048576` and `100% GPU`.
4. (Optional) Set `agent.local_stream_stale_timeout: 1800` in `~/.hermes/config.yaml` for uninterrupted 400K+ cold prefills.
5. (Optional) Run `ollama cp qwen4:1m qwen4:latest` if you want `qwen4:latest` itself to default to 1M on every session.
