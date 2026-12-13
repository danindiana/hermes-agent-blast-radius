# Addendum 19 — The 400K Token Wall on `qwen4:latest` (1M Context Model)

<p align="center">
  <img alt="model" src="https://img.shields.io/badge/model-qwen4%3Alatest%20(56.4B%20%2F%2035B--A3B)-8b5cf6">
  <img alt="ollama" src="https://img.shields.io/badge/Ollama-0.40.21%20(llamacpp)-000000">
  <img alt="context" src="https://img.shields.io/badge/context-412K%20wall%20%E2%86%92%201%2C048%2C576%20verified-2e8b57">
  <img alt="kv-cache" src="https://img.shields.io/badge/KV%20cache-100%25%20GPU%20(q4__0%2C%200%20CPU%20spill)-39d0ff">
  <img alt="diagrams" src="https://img.shields.io/badge/diagrams-6%20%C3%97%202%20formats-orange">
</p>

> **TL;DR:** A live [Hermes Agent](https://github.com/NousResearch/hermes-agent) session running `qwen4:latest` (native GGUF context: **1,048,576 tokens**) slammed into a hard wall right around **400K–412K tokens** — suddenly jumping from **7-second** cached prompt turns to **11.5-minute** full cold re-prefills while silently dropping early conversation history. Four separate layers interacted to create the wall, including **two genuine bugs in Hermes Agent's Ollama `/api/show` parser** (`agent/model_metadata.py:_ollama_show_context()`). All four layers were root-caused from live logs, fixed, and **verified live at true 1,048,576-token context with 100% GPU KV cache placement**.

Nothing here is speculative. Every number below comes directly from live `journalctl -u ollama` (`llama-server` build `59b716523`, verbosity 4), `~/.hermes/logs/agent.log`, `~/.hermes/state.db`, `/api/show`, `ollama ps`, `nvidia-smi`, and Hermes Agent's own Python source.

---

## Table of Contents

1. [Symptom & Environment](#1-symptom--environment)
2. [Layer 1 — The Hidden 412,000-Token Cap in Ollama](#2-layer-1--the-hidden-412000-token-cap-in-ollama)
3. [Layer 2 — Two Bugs in Hermes Agent's Ollama Context Detection](#3-layer-2--two-bugs-in-hermes-agents-ollama-context-detection)
4. [Layer 3 — Why Crossing 412,160 Tokens Becomes a 10-Minute Brick Wall](#4-layer-3--why-crossing-412160-tokens-becomes-a-10-minute-brick-wall)
5. [Layer 4 — Exact Dual-GPU VRAM Budget Math (412K vs. 1M, `q8_0` vs. `q4_0`)](#5-layer-4--exact-dual-gpu-vram-budget-math-412k-vs-1m-q8_0-vs-q4_0)
6. [Remediation Applied & Live Verification](#6-remediation-applied--live-verification)
7. [How to Reproduce / Apply on Your Own Machine](#7-how-to-reproduce--apply-on-your-own-machine)
8. [Rollback Commands](#8-rollback-commands)
9. [Files in This Sub-Folder](#9-files-in-this-sub-folder)

---

## 1. Symptom & Environment

### Observed Failure Mode
During a long autonomous research session (`local-946ecf9cad3ec81ebff5089bcdface66ca73cd31f0c55de82ee3f168bd3659ca`, 325+ messages), `qwen4:latest` ran smoothly for 89 consecutive API calls as context grew from `119,714` to `411,537` tokens — maintaining **98–100% KV cache reuse** (`1–15s` prompt eval, `24–26 tok/s` decode).

Then, immediately after API Call #89 (`411,537` total tokens):
- Call #90's input token count **dropped backward** from `~412K+` to `395,808` tokens, KV cache reuse dropped from **99% → 0%**, and latency exploded to **695.4 seconds (11m 35s)** (`610.6s` prompt eval alone).
- Call #91 immediately dropped again to **`227,725` tokens**, triggering a **second** 5m 46s cold re-prefill.
- Meanwhile, Hermes believed the model's context window was **1,048,576 tokens** (`_context_route.context_length: 1048576` in `state.db`, `1048576` in `context_length_cache.yaml`).

### Hardware & Software Stack (`calisota`)

| Component | Observed Value |
|---|---|
| **CPU** | AMD Ryzen 9 7950X3D (16C / 32T, AVX-512) |
| **System RAM** | `188 GiB` total (`166–178 GiB` free; `2 GiB` swap unused) |
| **GPU 0 (`CUDA0`)** | NVIDIA GeForce RTX 4080 SUPER — `16,376 MiB` (`15,926 MiB` CUDA) |
| **GPU 1 (`CUDA1`)** | NVIDIA GeForce RTX 5070 — `12,227 MiB` (`11,772 MiB` CUDA) |
| **Driver / CUDA** | NVIDIA `580.196.11` / CUDA `13.0` |
| **Ollama** | `0.40.21` (`llamacpp` runner, `llama-server` build `59b716523`) |
| **Model** | `qwen4:latest` (`qwen4exp`, `56.4B` total / `35B-A3B` MoE, `Q4_K_M`, `41` blocks = `31` GDN recurrent + `10` full attention + `1` draft MTP layer + `clip` `mmproj`, native `context_length = 1,048,576`) |
| **Hermes Agent** | `~/.hermes/hermes-agent` (Python `3.14.9`, provider `custom`, `base_url: http://localhost:11434/v1`) |

---

## 2. Layer 1 — The Hidden 412,000-Token Cap in Ollama

![Three-way context window split-brain](../diagrams/19_addendum_qwen4_400k_context_wall/01_context_window_disagreement.svg)

Inspecting `systemctl cat ollama` and `ps aux` immediately exposed the hard ceiling:

```ini
# /etc/systemd/system/ollama.service.d/override.conf:26
Environment="OLLAMA_CONTEXT_LENGTH=412000"
Environment="OLLAMA_KV_CACHE_TYPE=q8_0"
Environment="OLLAMA_FLASH_ATTENTION=1"
Environment="OLLAMA_NUM_PARALLEL=1"
Environment="OLLAMA_GPU_OVERHEAD=1073741824"
```

Because `qwen4:latest`'s Modelfile specifies sampling defaults (`temperature 1`, `top_k 20`, `top_p 0.95`, `draft_num_predict 4`) and **no `PARAMETER num_ctx`**, Ollama 0.40.21 applied `min(OLLAMA_CONTEXT_LENGTH, model_max_context) = 412000` and launched `llama-server` with `-c 412000`:

```text
/usr/local/lib/ollama/llama-server \
  --model /data/ollama/models/blobs/sha256-daea797e... \
  -c 412000 -np 1 --spec-type draft-mtp --spec-draft-n-max 4 \
  --cache-type-k q8_0 --cache-type-v q8_0 --flash-attn on -b 512 -ub 512
```

`llama-server` aligned `412000` to the 256-token KV cell boundary (`412160`) and explicitly logged:

```text
llama_context: n_ctx_seq (412160) < n_ctx_train (1048576) -- the full capacity of the model will not be utilized
```

Crucially, Ollama's `/api/show` endpoint **truthfully reports this effective cap** via a top-level field:

```json
{
  "serving_context_length": 412000,
  "model_info": {
    "qwen4exp.context_length": 1048576
  },
  "parameters": "temperature 1\ntop_k 20\ntop_p 0.95\ndraft_num_predict 4\n..."
}
```

---

## 3. Layer 2 — Two Bugs in Hermes Agent's Ollama Context Detection

![Two bugs in Hermes _ollama_show_context() and the fix](../diagrams/19_addendum_qwen4_400k_context_wall/05_hermes_metadata_bugs_and_fix.svg)

Why did Hermes still believe `qwen4:latest` had **1,048,576** tokens and fail to warn, clamp, or compact? We found **two distinct bugs** in `agent/model_metadata.py:_ollama_show_context()` (plus an OpenAI-compat `/v1` transport gap):

### Bug 1 — `serving_context_length` Is Completely Ignored
In `agent/model_metadata.py:577-597` (before our patch):

```python
def _ollama_show_context(data: dict[str, Any], *, gguf_first: bool, minimum: Optional[int] = None) -> Optional[int]:
    def _num_ctx():
        for line in data.get("parameters", "").split("\n"):
            parts = line.strip().split()
            if "num_ctx" in line and len(parts) >= 2:
                try:
                    yield int(parts[-1])
                except ValueError:
                    continue
    def _gguf():
        for key, value in data.get("model_info", {}).items():
            if "context_length" in key and isinstance(value, (int, float)):
                yield int(value)
    for reader in ((_gguf, _num_ctx) if gguf_first else (_num_ctx, _gguf)):
        ...
```

- `serving_context_length` was **referenced nowhere** in `hermes-agent/agent/`.
- When a local Ollama model has no Modelfile `PARAMETER num_ctx`, `_num_ctx()` yields nothing and Hermes falls straight through to `_gguf()` (`1,048,576`), completely missing Ollama's actual `serving_context_length: 412000`.
- Hermes cached `qwen4:latest@http://localhost:11434/v1: 1048576` in `~/.hermes/context_length_cache.yaml` and `~/.hermes/cache/local_endpoint_probes.json`.

### Bug 2 (Discovered Live During Fix) — Scientific-Notation `num_ctx` Fails `int()` with `ValueError`
When we created `qwen4:1m` with `PARAMETER num_ctx 1048576`, Ollama's `/api/show` serialized `parameters` using Go's `%g` float format:

```text
num_ctx                        1.048576e+06
```

In Python, `int("1.048576e+06")` raises **`ValueError`**! That means **any** Ollama Modelfile with `PARAMETER num_ctx >= 1000000` silently failed `_num_ctx()` and fell through to `_gguf()`.

### Plus: Ollama's `/v1/chat/completions` Ignores `extra_body.options.num_ctx`
Hermes's `CustomProfile` (`plugins/model-providers/custom/__init__.py:66-67`) injects:

```python
if ollama_num_ctx:
    extra_body["options"] = {"num_ctx": ollama_num_ctx}
```

Ollama's OpenAI-compatible `/v1/chat/completions` handler ignores `options.num_ctx` (unlike native `/api/chat`). Even when Hermes believed `num_ctx = 1048576` (or `model.context_length: 262144` from `config.yaml`), Ollama remained locked to `-c 412000`.

---

## 4. Layer 3 — Why Crossing 412,160 Tokens Becomes a 10-Minute Brick Wall

![Live forensic cascade](../diagrams/19_addendum_qwen4_400k_context_wall/02_wall_cascade_timeline.svg)

### Exact Timeline from Live Logs (`2026-12-13`)

| Time (CST) | Call / Task | Prompt (`in`) | Output (`out`) | Total | Cache Hit | Latency | What Happened |
|---|---|---:|---:|---:|---:|---:|---|
| `13:38:01` | Call #84 (`171008`) | `386,234` | `6,818` | `393,052` | `100%` | `263.0s` | Normal append-only turn (`2.0s` prompt eval) |
| `13:41:02` | Call #86 (`174xxx`) | `396,515` | `3,622` | `400,137` | `100%` | `146.3s` | Normal append-only turn |
| `13:46:29` | Call #89 (`175781`) | `404,934` | `6,603` | **`411,537`** | `99%` | `284.6s` | `7.3s` prompt eval — only `623` tokens below `412,160` |
| `13:46:30` | `terminal` tool | — | `+1,750 chars` | **`> 412,160`** | — | `0.58s` | Crosses Ollama's `412,160`-token ceiling |
| `13:46:31` | Call #90 (`178704`) | **`395,808`** | `2,046` | `397,854` | **`0%`** | **`695.4s`** | **WALL HIT:** front-truncated after `15,767`-tok sys prompt; `610.6s` cold prefill |
| `13:58:05` | `max_turns: 90` | — | — | — | — | — | Exhausted `agent.max_turns: 90` → `handle_max_iterations()` user nudge |
| `13:58:06` | Call #91 (`180351`) | **`227,725`** | summary | — | **`0%`** | `~346s+` | Qwen4 renderer stripped `586,643` chars of prior `<think>` → second cold prefill |

### Why `qwen4exp`'s Hybrid Recurrent Architecture Makes Front-Truncation Catastrophic

![Hybrid GDN checkpoint trap](../diagrams/19_addendum_qwen4_400k_context_wall/03_hybrid_gdn_checkpoint_trap.svg)

1. **Silent front-truncation at token `15,767`:** When Call #90 exceeded `412,160` tokens, Ollama kept the `15,767`-token system prompt and excised the oldest non-system messages (`idx=0..4`, ~16.5K tokens — including the session's prior `_compressed_summary`!).
2. **All 32 recurrent checkpoints missed:** `qwen4exp` has **31 recurrent GDN (linear-attention) layers** + 10 full-attention layers. Recurrent hidden states cannot be partially sliced mid-sequence; `llama-server` can only restore a checkpoint at or before the divergence point (`15,767`). Because `llama-server` retains at most 32 rolling checkpoints (`min spacing = 8192`), by Call #89 all 32 had slid forward into `[363,339..404,930]`. None was `<= 15,767`:
   ```text
   slot select:     checking sim = 0.040 (15767/395808) > 0.100
   slot operator(): forcing full prompt re-processing due to lack of cache data
                    (likely due to SWA or hybrid/recurrent memory)
   slot operator(): erased invalidated context checkpoint (pos_min = 363339 ... 404929)
   ```
3. **RAM prompt cache also overflowed (`8,192 MiB` limit):**
   ```text
   srv prompt_save: saving prompt with length 411536, total state size = 6451.505 MiB (draft: 1023.565 MiB)
   srv alloc:       prompt state size 8668.701 MiB exceeds cache size limit 8192.000 MiB, skipping
   ```
4. **Infinite 10-minute wall loop:** Because Hermes still held all `412K+` tokens in history and did not know Ollama had dropped the front, every subsequent turn re-triggered front-truncation at `15,767` → **10-minute cold re-prefill on every single turn** plus silent context amnesia.
5. **Secondary `max_turns: 90` cliff at `13:58:06`:** Appending the `handle_max_iterations()` user nudge triggered Qwen4's chat renderer to strip historical `<think>` / `reasoning_content` (`586,643` chars ≈ 170K–190K tokens across active messages; remaining `630,387` chars ≈ 210K tokens + `15,767` system ≈ `226K` vs. observed `227,725` tokens!), causing a second `LCP = 15,767` miss and a second 5.8-minute cold prefill.

---

## 5. Layer 4 — Exact Dual-GPU VRAM Budget Math (412K vs. 1M, `q8_0` vs. `q4_0`)

![Dual-GPU VRAM budget](../diagrams/19_addendum_qwen4_400k_context_wall/04_vram_budget_412k_vs_1m.svg)

`qwen4:latest` (`qwen4exp`) is remarkably memory-efficient at 1M context because **only 10 of 41 layers use full attention** (the other 31 are O(1) recurrent GDN layers costing `71.49 MiB` total regardless of context length!). However, Ollama also enables a 1-layer **draft MTP model** (`--spec-type draft-mtp`) whose KV + indexer cache stays in **`f16`** regardless of `OLLAMA_KV_CACHE_TYPE`.

| Configuration | Main KV (`10L`) | Main Sparse Idx (`10L`) | Draft MTP KV+Idx (`1L f16`) | Recurrent GDN (`40L f32`) | Total Context VRAM | Measured / Projected GPU Usage | Verdict |
|---|---:|---:|---:|---:|---:|---|---|
| **412K + `q8_0` (Before)** | `4,276.6 MiB` | `1,069.1 MiB` | `1,006.3 MiB` | `71.5 MiB` | **`6.27 GiB`** | GPU0 `15,294` / GPU1 `8,272 MiB` (measured) | Hits 412K wall |
| **1M + `q8_0` (Projected)** | `10,880 MiB` | `2,720 MiB` | `2,560 MiB` | `71.5 MiB` | **`15.85 GiB`** | `~23.9 / 25.0 GiB` min before MoE | Tight on RTX 5070; ~2 MoE layers on GPU |
| **1M + `q4_0` (Applied & Verified)** | **`5,760.0 MiB`** | **`1,440.0 MiB`** | **`2,560.0 MiB`** | **`71.5 MiB`** | **`9.60 GiB`** | **GPU0 `14,331` / GPU1 `5,777 MiB` (measured)** | **100% GPU KV, 0 MiB CPU KV spill, 8.5 GiB headroom** |

Notice how `q4_0` reduces `qwen4`'s main KV + indexer footprint by the exact block ratio `18 / 34 = 0.5294×` (`13.28 GiB → 7.03 GiB`), allowing `llama-server`'s `--fit` allocator to place all 10 full-attention KV layers + recurrent state cleanly on the RTX 4080 SUPER (`CUDA0`) and all draft MTP `f16` KV buffers cleanly on the RTX 5070 (`CUDA1`) with **zero CPU KV spill** and **8.5 GiB combined VRAM headroom**.

*(Bonus observation: During the brief 412K `q4_0` reload before switching to `qwen4:1m`, prompt processing speed also jumped from `~650 tok/s` under `q8_0` to `~875 tok/s` (+34%) due to extra MoE GPU headroom.)*

---

## 6. Remediation Applied & Live Verification

![Live verification after remediation](../diagrams/19_addendum_qwen4_400k_context_wall/06_live_verification_after_fix.svg)

All changes were applied with timestamped backups and verified live:

1. **Flushed stalled `llama-server` & switched KV cache to `q4_0`:**
   - Backed up `/etc/systemd/system/ollama.service.d/override.conf` → `override.conf.bak.1797192388`.
   - Updated `OLLAMA_KV_CACHE_TYPE=q8_0` → `q4_0` (keeping `OLLAMA_CONTEXT_LENGTH=412000` so other 1M-capable models don't unexpectedly blow VRAM).
   - Ran `systemctl daemon-reload && systemctl restart ollama.service`.
2. **Created per-model `qwen4:1m` alias** ([`modelfiles/Modelfile.qwen4-1m`](modelfiles/Modelfile.qwen4-1m)):
   - Zero extra disk usage (shares all model & projector blobs with `qwen4:latest`).
   - Verified `llama-server` launched with `-c 1048576 --cache-type-k q4_0 --cache-type-v q4_0`:
     ```text
     NAME        ID              SIZE      PROCESSOR    CONTEXT    RUNNER      UNTIL
     qwen4:1m    b1cdd6564783    9.0 GB    100% GPU     1048576    llamacpp    59 minutes from now
     ```
     ```text
     0, NVIDIA GeForce RTX 4080 SUPER, 14331 MiB, 16376 MiB, 46°C
     1, NVIDIA GeForce RTX 5070,        5777 MiB, 12227 MiB, 43°C
     ```
     - `llama_context: n_ctx = 1048576`, `n_ctx_seq = 1048576` (**0 truncation warnings**).
     - `load_tensors: offloaded 42/42 layers to GPU`; **0 MiB CPU KV cache**.
3. **Patched Hermes `agent/model_metadata.py`** ([`patches/hermes_ollama_serving_ctx.patch`](patches/hermes_ollama_serving_ctx.patch)):
   - Added `_serving_ctx()` to honor Ollama 0.40+'s `serving_context_length`.
   - Fixed `_num_ctx()` to parse scientific notation (`1.048576e+06`).
   - Added 2 unit tests in `tests/agent/test_ollama_num_ctx.py`.
   - Verified live against `http://localhost:11434/v1` using Hermes's Python 3.14 runtime:
     ```text
     query_ollama_num_ctx(qwen4:latest):          412000
     query_ollama_num_ctx(qwen4:1m):              1048576
     _query_local_context_length(qwen4:latest):   412000
     _query_local_context_length(qwen4:1m):       1048576
     get_model_context_length(qwen4:latest):      412000
     get_model_context_length(qwen4:1m):          1048576
     ```
4. **Cleaned Hermes config & stale caches:**
   - Removed leftover `model.context_length: 262144` pin from `~/.hermes/config.yaml` (backed up to `config.yaml.bak-1797192425`) and raised `agent.max_turns: 90` → `200`.
   - Updated `~/.hermes/context_length_cache.yaml` (`qwen4:latest: 412000`, `qwen4:1m: 1048576`) and cleared stale `~/.hermes/cache/local_endpoint_probes.json`.
   - Active session `local-946ecf9c...` (`327` messages) remained intact in `~/.hermes/state.db`.

---

## 7. How to Reproduce / Apply on Your Own Machine

```bash
# 1. Create the 1M Modelfile alias (shares blobs with qwen4:latest)
ollama create qwen4:1m -f qwen4-400k-context-wall/modelfiles/Modelfile.qwen4-1m

# 2. (For 24-28 GiB VRAM systems) Switch Ollama KV cache to q4_0
sudo cp /etc/systemd/system/ollama.service.d/override.conf \
        /etc/systemd/system/ollama.service.d/override.conf.bak.$(date +%s)
sudo sed -i 's/OLLAMA_KV_CACHE_TYPE=q8_0/OLLAMA_KV_CACHE_TYPE=q4_0/' \
        /etc/systemd/system/ollama.service.d/override.conf
sudo systemctl daemon-reload && sudo systemctl restart ollama.service

# 3. Apply the Hermes metadata patch (fixes serving_context_length + 1e+06 num_ctx)
git -C ~/.hermes/hermes-agent apply /path/to/patches/hermes_ollama_serving_ctx.patch

# 4. Clear stale Hermes probe cache & switch model in Hermes
rm -f ~/.hermes/cache/local_endpoint_probes.json
# In Hermes CLI: /model qwen4:1m
```

---

## 8. Rollback Commands

```bash
# Restore Ollama q8_0 KV cache
sudo cp /etc/systemd/system/ollama.service.d/override.conf.bak.1797192388 \
        /etc/systemd/system/ollama.service.d/override.conf
sudo systemctl daemon-reload && sudo systemctl restart ollama.service

# Remove qwen4:1m alias (optional)
ollama rm qwen4:1m

# Restore Hermes config, cache, and code
cp ~/.hermes/config.yaml.bak-1797192425 ~/.hermes/config.yaml
cp ~/.hermes/context_length_cache.yaml.bak-1797192425 ~/.hermes/context_length_cache.yaml
git -C ~/.hermes/hermes-agent checkout -- agent/model_metadata.py tests/agent/test_ollama_num_ctx.py
```

---

## 9. Files in This Sub-Folder

| File | Description |
|---|---|
| [`README.md`](README.md) | This complete write-up with embedded Graphviz diagrams |
| [`SESSION.md`](SESSION.md) | Prioritized findings (P0–P2), full forensic timeline (`09:03` → `14:03`), and command inventory |
| [`ROOT_CAUSE_ANALYSIS.md`](ROOT_CAUSE_ANALYSIS.md) | Four-layer technical deep dive & exact MiB VRAM tables |
| [`REMEDIATION_PLAN.md`](REMEDIATION_PLAN.md) | Ranked fix strategies (A1/A2/A3/B), Hermes fixes, and verification checklist |
| [`REMEDIATION_EXECUTION_LOG.md`](REMEDIATION_EXECUTION_LOG.md) | Exact commands run, backup paths, live 1M verification output, and rollback steps |
| [`UPSTREAM_ISSUE_DRAFT.md`](UPSTREAM_ISSUE_DRAFT.md) | Filed upstream as [NousResearch/hermes-agent#169436](https://github.com/NousResearch/hermes-agent/issues/169436) with PR [#169437](https://github.com/NousResearch/hermes-agent/pull/169437) |
| [`modelfiles/Modelfile.qwen4-1m`](modelfiles/Modelfile.qwen4-1m) | Minimal 2-line Ollama Modelfile alias for true `1,048,576` context |
| [`patches/hermes_ollama_serving_ctx.patch`](patches/hermes_ollama_serving_ctx.patch) | Surgical 13-line fix + 2 unit tests for `agent/model_metadata.py` |
| [`../diagrams/19_addendum_qwen4_400k_context_wall/`](../diagrams/19_addendum_qwen4_400k_context_wall/) | 6 Graphviz `.dot` sources + CI-verified `.svg` and `.png` renders |
