# Investigation Session Log — Hermes `qwen4:latest` 400K Context Wall

- **Date:** `2026-12-13 13:58:09 CST` (investigation completed `14:04 CST`)
- **Unix Timestamp:** `1797191889`
- **Hostname:** `calisota`
- **Hardware:** AMD Ryzen 9 7950X3D (16C/32T, AVX-512), 188 GiB RAM (`166 GiB` available, `2 GiB` swap unused), GPU 0: NVIDIA GeForce RTX 4080 SUPER (`16,376 MiB` total / `15,926 MiB` CUDA), GPU 1: NVIDIA GeForce RTX 5070 (`12,227 MiB` total / `11,772 MiB` CUDA), Driver `580.196.11` / CUDA `13.0`
- **Active Processes Observed:**
  - `PID 2345`: `hermes` gateway (`07:35:46`)
  - `PID 6095`: `/usr/local/bin/ollama serve` (`07:35:51`, Ollama `0.40.21`)
  - `PID 72035`: `hermes` interactive CLI session (`08:59:55`)
  - `PID 75575`: `/usr/local/lib/ollama/llama-server ... -c 412000 -np 1 --spec-type draft-mtp --spec-draft-n-max 4 --cache-type-k q8_0 --cache-type-v q8_0 --flash-attn on -b 512 -ub 512` (`09:03:43`)
- **Live Hermes Session:** `local-946ecf9cad3ec81ebff5089bcdface66ca73cd31f0c55de82ee3f168bd3659ca` (*"Papergraph MCP novel concept creation session"*)
- **Changes Made to Live System:** Executed full remediation (`14:06–14:09 CST`) after user approval — see [REMEDIATION_EXECUTION_LOG.md](REMEDIATION_EXECUTION_LOG.md) for backups, diffs, live 1M-context GPU verification, and rollback commands.

---

## Findings by Severity

### P0 — Primary Causes of the 400K / 412K Token Wall

1. **Ollama Systemd Override Hard-Caps Default Context to `412,000` Tokens:**
   - `/etc/systemd/system/ollama.service.d/override.conf:26` sets `Environment="OLLAMA_CONTEXT_LENGTH=412000"` (carried over since before Dec 2, 2026; earlier Oct 2026 backups had `500000`, and Sep 2026 had `131072`).
   - `qwen4:latest` has native GGUF `qwen4exp.context_length = 1048576` and **no** `PARAMETER num_ctx` in its Modelfile.
   - Ollama therefore started `llama-server` with `-c 412000` (padded to `n_ctx = 412160`) and reported `serving_context_length: 412000` on `/api/show`.
   - `llama-server` explicitly logged on load (`09:03:54`):
     `llama_context: n_ctx_seq (412160) < n_ctx_train (1048576) -- the full capacity of the model will not be utilized`

2. **Hermes Believes `qwen4:latest` Has 1,048,576 Tokens (Silent Window Disagreement):**
   - `agent/model_metadata.py:_ollama_show_context()` checks only Modelfile `parameters.num_ctx` and `model_info.*.context_length`; it **never reads Ollama 0.40+'s top-level `serving_context_length` field** (`grep` confirmed zero references to `serving_context_length` in `~/.hermes/hermes-agent/agent/`).
   - Consequently, `~/.hermes/context_length_cache.yaml` cached `qwen4:latest@http://localhost:11434/v1: 1048576`, and `state.db` recorded `_context_route.context_length: 1048576`.
   - Hermes's `CustomProfile` (`plugins/model-providers/custom/__init__.py:66-67`) injects `extra_body["options"] = {"num_ctx": ollama_num_ctx}` on `/v1/chat/completions`, which Ollama's OpenAI-compatible `/v1` handler does not apply to raise the running `llama-server` context beyond `OLLAMA_CONTEXT_LENGTH=412000`.

3. **Catastrophic Wall Behavior Above 412,160 Tokens (Silent Front-Truncation + Hybrid Recurrent Cache Thrash):**
   - At `13:46:29`, Call #89 finished at **`411,537` total tokens** (`in=404934, out=6603`, `99%` KV cache hit).
   - On Call #90 (`13:46:31`), adding the 1,750-char `terminal` tool result crossed `412,160`. Ollama silently dropped the oldest messages immediately after the `15,767`-token system prompt (dropping `idx=0..4`, including the `_compressed_summary` message), reducing the prompt to `395,808` tokens.
   - Because `qwen4exp` has 31 recurrent GDN layers whose state can only be rewound to a saved checkpoint, and all 32 checkpoints sat in `[363339..404930]` (none `<= 15767`), `llama-server` invalidated every checkpoint and **re-prefilled all `395,808` tokens from token 0 (`610.6s` = 10m10s, total call latency `695.4s`)**.
   - Without raising `n_ctx` or compacting in Hermes, **every subsequent turn above 412K repeats this 10-minute cold re-prefill** while silently deleting older conversation context.

### P1 — Compounding Factors & Secondary Bottlenecks

4. **`llama-server` RAM Prompt Cache Limit (`8,192 MiB`) Overflowed at 411.5K Tokens:**
   - At `13:46:31`, `llama-server` logged:
     `srv prompt_save: - saving prompt with length 411536, total state size = 6451.505 MiB (draft: 1023.565 MiB)`
     `srv alloc: - prompt state size 8668.701 MiB exceeds cache size limit 8192.000 MiB, skipping`
   - Single-slot in-place LCP reuse still works when prefixes are strictly append-only, but any slot eviction or concurrent prompt switch (e.g., `bg-review` thread seen at `10:44–11:22`) loses the RAM prompt cache completely above ~395K–400K tokens.

5. **Hermes `agent.max_turns: 90` Triggered Right After the 412K Hit (`13:58:06`):**
   - Call #90 (`13:58:05`) exhausted `agent.max_turns: 90` in `~/.hermes/config.yaml:11`.
   - `turn_finalizer.py` invoked `handle_max_iterations()`, appending a new `user` nudge (`MAX_ITERATIONS_SUMMARY_REQUEST`).
   - Appending a new `user` message caused Ollama's `qwen4` renderer to strip historical `<think>` / `reasoning_content` (`586,643` chars ≈ 170K–190K tokens across active messages), dropping `task 180351` from `397,853` to **`227,725` tokens** and triggering a *second* cold re-prefill (`~346s` / 5.8 min at ~650 tok/s, still at 86% / `195,072` tokens at `14:03:09`).

6. **Hermes Config Misalignments in `~/.hermes/config.yaml`:**
   - `compression.enabled: false` (line 100) — no proactive compaction or safety net before hitting server limits.
   - `model.context_length: 262144` (line 5) — left over for default model `nanbeige4.3:33b-256k`; would actively cap `qwen4:latest` to 262K if `qwen4:latest` were set as `model.default`.

### P2 — Hardware / VRAM Constraint for 1,048,576 Context

7. **RTX 5070 (`CUDA1`, 11.77 GiB) Is Tight at 1M Context Under `q8_0` KV Cache:**
   - Under current `OLLAMA_KV_CACHE_TYPE=q8_0` (plus `f16` draft MTP KV cache, which does not obey `OLLAMA_KV_CACHE_TYPE`), 1,048,576 tokens require **`15.78 GiB`** of KV + sparse indexer VRAM (`13.28 GiB` main + `2.50 GiB` draft) on top of ~`8.1 GiB` of fixed dense/compute/`mmproj` VRAM (`~23.9 GiB` total vs. `~25.0 GiB` usable across both GPUs).
   - Switching to `OLLAMA_KV_CACHE_TYPE=q4_0` reduces 1M context VRAM to **`9.53 GiB`** (`7.03 GiB` main + `2.50 GiB` draft), keeping `~7.4 GiB` of VRAM free for ~13–14 MoE layers on GPU and preventing `CUDA1` spill.

---

## Live Session Forensic Timeline (`2026-12-13`)

| Time (CST) | Component | Event / Telemetry |
|---|---|---|
| `08:59:55` | Hermes CLI (`PID 72035`) | Started interactive session; default config pointed to `nanbeige4.3:33b-256k` (`model.context_length: 262144`). |
| `09:03:40` | Hermes → Ollama | User switched model to `qwen4:latest`; session `local-946ecf9c...` created with `_context_route.context_length = 1048576`. |
| `09:03:43–55` | Ollama → `llama-server` (`PID 75575`) | Started `qwen4:latest` with `-c 412000` (`n_ctx = 412160`) from `OLLAMA_CONTEXT_LENGTH=412000`. Offloaded 42/42 layers' dense weights + 19 MoE layers to GPU (`CUDA0: 13,449 MiB`, `CUDA1: 8,291 MiB`) and `23,564 MiB` MoE experts to Host RAM. |
| `09:04–09:48` | Hermes | Earlier turn compacted (`197` messages compacted into `_compressed_summary` row `id=36534`, `36,934` chars). |
| `10:56:48` | Hermes | Turn 1 (`# DNSM Phase II ...`) began (`history=123`, `API call #1: in=119,714`). |
| `11:08–13:41` | Hermes / Ollama | Calls `#1`–`#88` grew smoothly from `119,714` → `401,161` tokens with **98–100% KV cache reuse** (`1–15s` prompt eval, `24–26 tok/s` decode). |
| `13:46:29` | Hermes / Ollama | **Call #89 (`task 175781`)**: `in=404,934`, `out=6,603`, **`total=411,537`** (`99%` cache hit, `truncated=0`). Only `623` tokens below `n_ctx_slot = 412,160`. |
| `13:46:30` | Hermes | `tool terminal` returned `1,750` chars (~550 tokens), pushing the next prompt over `412,160`. |
| `13:46:31` | Ollama (`task 178704`) | **412K WALL HIT:** Prompt silently front-truncated after `15,767`-token system prompt (`~412K → 395,808`); LCP dropped to `4.0%`; `8668.7 MiB > 8192 MiB` RAM prompt cache skipped; all 32 recurrent checkpoints invalidated; full cold re-prefill started (`0 → 395,808`). |
| `13:58:05` | Hermes / Ollama | **Call #90 (`task 178704`) completed:** `in=395,808`, `out=2,046`, `total=397,854`, **`latency=695.4s`** (`610.6s` prompt eval + `83.4s` decode). Hit `agent.max_turns: 90`. |
| `13:58:06–08` | Hermes → Ollama (`task 180351`) | `handle_max_iterations()` appended user summary nudge; Qwen4 renderer stripped prior `<think>` reasoning (`586,643` chars); prompt dropped to **`227,725` tokens** (`LCP = 15,767 / 227,725 = 6.9%`); second cold re-prefill began. |
| `14:03:09` | Ollama (`task 180351`) | Prompt processing at `195,072 / 227,725` (`86%`, `301.2s` elapsed, `647.6 tok/s`) — ~50s remaining before summary generation. |

---

## Key Evidence & Commands Used

- `ps -eo pid,ppid,user,stat,start,etime,comm,args` & `ollama ps` & `ollama list` & `ollama --version`
- `systemctl cat ollama` & `diff -u /etc/systemd/system/ollama.service.d/override.conf.bak.1796230334 /etc/systemd/system/ollama.service.d/override.conf`
- `ollama show qwen4:latest --verbose` & `POST http://localhost:11434/api/show` (`serving_context_length: 412000`)
- `nvidia-smi`, `free -h`, `lscpu`
- `journalctl -u ollama --since "2026-12-13 09:03:43"` (startup `common_params_fit_impl`, `llama_kv_cache`, `llama_memory_recurrent`, and `13:46:29–14:03:09` slot/checkpoint traces)
- `~/.hermes/config.yaml`, `~/.hermes/context_length_cache.yaml`, `~/.hermes/logs/agent.log`, `~/.hermes/logs/errors.log`, `~/.hermes/state.db` (`sessions` & `messages` tables)
- `~/.hermes/hermes-agent/agent/{model_metadata.py,agent_init_ollama.py,agent_init.py,chat_completion_helpers.py,turn_finalizer.py,conversation_loop.py}` and `plugins/model-providers/custom/__init__.py`
