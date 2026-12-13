# Four-Layer Root Cause Analysis — `qwen4:latest` 400K Token Context Wall

This document details every layer of the stack involved in the ~400K (specifically **412,000 / 412,160**) token wall observed in the live Hermes session on `calisota`.

---

## Layer 1 — Ollama Hard Cap (`OLLAMA_CONTEXT_LENGTH=412000`)

### Exact Configuration
`/etc/systemd/system/ollama.service.d/override.conf` (last modified `2026-12-02 11:20:58 CST`):

```ini
[Service]
Environment="CUDA_VISIBLE_DEVICES=0,1"
Environment="OLLAMA_SCHED_SPREAD=true"
Environment="OLLAMA_NUM_GPU=2"
Environment="OLLAMA_FLASH_ATTENTION=1"
Environment="OLLAMA_KV_CACHE_TYPE=q8_0"
Environment="OLLAMA_MAX_LOADED_MODELS=3"
Environment="OLLAMA_NUM_PARALLEL=1"
Environment="OLLAMA_GPU_OVERHEAD=1073741824"
Environment="OLLAMA_KEEP_ALIVE=1h"
Environment="OLLAMA_HOST=0.0.0.0:11434"
Environment="OLLAMA_CONTEXT_LENGTH=412000"
Environment="OLLAMA_MODELS=/data/ollama/models"
```

### How Ollama Resolved `qwen4:latest`'s Context Window
1. `qwen4:latest`'s GGUF header advertises `qwen4exp.context_length = 1048576` (1M tokens).
2. `qwen4:latest`'s Modelfile sets sampling parameters (`temperature 1`, `top_k 20`, `top_p 0.95`, `draft_num_predict 4`, `min_p 0`, `presence_penalty 0`, `repeat_penalty 1`) and **no `PARAMETER num_ctx`**.
3. When a model has no Modelfile `num_ctx`, Ollama uses `min(OLLAMA_CONTEXT_LENGTH, model_max_context) = min(412000, 1048576) = 412000`.
4. Ollama launched `llama-server` (`PID 75575`) with `-c 412000`:
   ```text
   /usr/local/lib/ollama/llama-server \
     --model /data/ollama/models/blobs/sha256-daea797e... \
     --port 40639 --host 127.0.0.1 --no-webui --offline \
     -c 412000 -np 1 --log-verbosity 4 --no-log-prefix --no-log-timestamps \
     --no-jinja --chat-template chatml \
     --mmproj /data/ollama/models/blobs/sha256-fa336266... \
     --spec-type draft-mtp --spec-draft-n-max 4 --spec-draft-backend-sampling \
     --cache-type-k q8_0 --cache-type-v q8_0 --flash-attn on -b 512 -ub 512
   ```
5. `llama-server` aligned `412000` upward to the 256-token KV cell boundary (`412160`) and warned:
   ```text
   llama_context: n_ctx_seq (412160) < n_ctx_train (1048576) -- the full capacity of the model will not be utilized
   ```
6. Ollama's `/api/show` endpoint **truthfully reports this effective cap** in a top-level JSON field introduced in recent Ollama releases:
   ```json
   "serving_context_length": 412000
   ```

### Historical Context of `412000`
Drop-in backups in `/etc/systemd/system/ollama.service.d/` show the progression:
- `2026-09-14` (`context.conf.bak-*`): `OLLAMA_CONTEXT_LENGTH=131072`
- `2026-09-20` – `2026-10-21` (`override.conf.bak-*`): `OLLAMA_CONTEXT_LENGTH=500000`
- `2026-12-02` (`override.conf.bak.1796230334` & current `override.conf`): `OLLAMA_CONTEXT_LENGTH=412000`

It was lowered to `412000` prior to `qwen4:latest` being pulled (~8 days ago, Dec 5), likely to fit an earlier model inside dual-GPU VRAM without spilling.

---

## Layer 2 — Hermes Agent Window Disagreement & `/v1` `num_ctx` Blind Spot

### Bug A: Hermes Ignores Ollama's `serving_context_length`
In `/home/smduck/.hermes/hermes-agent/agent/model_metadata.py:577-597`:

```python
def _ollama_show_context(data: dict[str, Any], *, gguf_first: bool, minimum: Optional[int] = None) -> Optional[int]:
    def _num_ctx():
        for line in data.get("parameters", "").split("\n"):
            parts = line.strip().split()
            if "num_ctx" in line and len(parts) >= 2:
                ...
    def _gguf():
        for key, value in data.get("model_info", {}).items():
            if "context_length" in key and isinstance(value, (int, float)):
                yield int(value)
    for reader in ((_gguf, _num_ctx) if gguf_first else (_num_ctx, _gguf)):
        ...
```

Because `qwen4:latest`'s `/api/show` response has:
- `parameters`: no `num_ctx` line
- `serving_context_length`: `412000` (ignored by Hermes — zero occurrences of `serving_context_length` exist anywhere in `hermes-agent/agent/`)
- `model_info["qwen4exp.context_length"]`: `1048576`

Hermes falls through to `_gguf()` and records **`1,048,576`**:
- `~/.hermes/context_length_cache.yaml`: `qwen4:latest@http://localhost:11434/v1: 1048576`
- `~/.hermes/state.db` (`sessions.model_config`): `"_context_route": {"model": "qwen4:latest", ..., "context_length": 1048576}`

### Bug B: `/v1/chat/completions` Ignores `extra_body.options.num_ctx`
Hermes's `CustomProfile` (`plugins/model-providers/custom/__init__.py:66-67`) attempts to override Ollama's context window per request:

```python
if ollama_num_ctx:
    extra_body["options"] = {"num_ctx": ollama_num_ctx}
```

However, Hermes connects to Ollama via OpenAI-compatible `http://localhost:11434/v1` (`/v1/chat/completions`), not native `/api/chat`. Ollama's OpenAI compatibility layer does not accept `options.num_ctx` to resize an active `llama-server` context slot — proved empirically because neither `config.yaml`'s `model.context_length: 262144` nor `context_length_cache.yaml`'s `1048576` changed `llama-server`'s `-c 412000`.

### Config Amplification in `~/.hermes/config.yaml`
- `compression.enabled: false` (line 100): Even if Hermes had known the 412K ceiling, auto-compression was turned off. (And if turned on with `threshold: 0.92` against Hermes's mistaken `1,048,576` window, it would not have fired until `~964K` tokens — more than 2.3× past Ollama's actual `412,160` limit.)
- `model.context_length: 262144` (line 5): Configured for `model.default: nanbeige4.3:33b-256k`. When the user switches to `qwen4:latest` at runtime via `/model`, Hermes probes `qwen4:latest` (`1,048,576`), whereas setting `qwen4:latest` as `model.default` without removing/updating `model.context_length` would clamp Hermes's compressor and `_ollama_num_ctx` down to `262,144`!

---

## Layer 3 — Exact Mechanics of the "Wall" Hit at `13:46:31` and `13:58:06`

### Event 1: Crossing `412,160` on Call #90 (`13:46:31`, `task 178704`)
- **Call #89 (`13:46:29`)** ended at `404,934` prompt + `6,603` completion = **`411,537` tokens** (`623` tokens below `n_ctx_slot = 412,160`, `99%` cache hit, `7.3s` prompt eval).
- **Tool return (`13:46:30`)** appended `1,750` chars (`~550+` tokens) + chat framing, crossing `412,160`.
- **Silent front-truncation:** Ollama kept the `15,767`-token system prompt and dropped the oldest non-system messages (`idx=0..4`, ~16.5K tokens including the prior `_compressed_summary` message `id=36534`), reducing the rendered prompt to **`395,808` tokens**.
- **Prefix & hybrid-checkpoint collapse:**
  ```text
  slot select:     checking sim = 0.040 (15767/395808) > 0.100
  srv prompt_save: saving prompt with length 411536, total state size = 6451.505 MiB (draft: 1023.565 MiB)
  srv alloc:       prompt state size 8668.701 MiB exceeds cache size limit 8192.000 MiB, skipping
  slot operator(): new prompt, n_ctx_slot = 412160, n_keep = 4, task.n_tokens = 395808
  slot operator(): forcing full prompt re-processing due to lack of cache data
                   (likely due to SWA or hybrid/recurrent memory)
  slot operator(): erased invalidated context checkpoint (pos_min = 363339 ... 404929)
  ```
- **Why this feels like an immovable wall:**
  1. `qwen4exp` has 31 GDN recurrent layers whose hidden state cannot be sliced mid-sequence; `llama-server` can only restore a checkpoint at or before the divergence point (`15,767`). All 32 checkpoints had slid forward to `[363339..404929]`, so **zero tokens could be reused**.
  2. Cold re-prefilling `395,808` tokens at `648 tok/s` took **`610.6 seconds` (10m 10s)** — total latency **`695.4s`**.
  3. Because Hermes still held all `412K+` tokens in memory and did not know Ollama had truncated them, every subsequent turn would re-trigger front-truncation at token `15,767`, causing **a 10-minute cold prefill on EVERY turn** plus progressive silent amnesia of earlier conversation history.

### Event 2: `agent.max_turns: 90` Summary Trigger (`13:58:06`, `task 180351`)
- Call #90 (`13:58:05`) also hit `agent.max_turns: 90` (`~/.hermes/config.yaml:11`).
- `turn_finalizer.py` invoked `handle_max_iterations()`, which appended a new `user` message (`MAX_ITERATIONS_SUMMARY_REQUEST`).
- In Qwen3/Qwen4's chat renderer (`renderer: qwen4`), historical `<think>` / `reasoning_content` blocks on assistant messages **before the latest `user` message** are stripped from the rendered prompt.
- Verification against `~/.hermes/state.db` (`325` active messages):
  - `content` = `319,219` chars, `tool_calls` = `311,168` chars → **`630,387` chars** (`~210,129` tokens + `15,767` system = **`~225.9K` tokens**)
  - `reasoning` = **`586,643` chars** (`~195.5K` tokens)
  - Actual `task 180351` rendered length = **`227,725` tokens** (exact match to stripping historical reasoning!).
- Because stripping reasoning mutated tokens right after `15,767` (`LCP = 15,767 / 227,725 = 6.9%`), `llama-server` again had no checkpoint `<= 15,767` and started a second full cold re-prefill (`~346s` / 5.8 minutes).

---

## Layer 4 — Hardware & VRAM Feasibility Math for 1,048,576 Tokens on `calisota`

### Model Architecture (`qwen4:latest` / `qwen4exp`)
- **Total parameters:** `56.4B` (`35B-A3B` MoE, `256` experts, `8` active per token, `Q4_K_M`, `36 GB` on disk / `34,395 MiB` loaded weights).
- **41 transformer blocks + output:**
  - **31 recurrent (GDN / linear-attention) layers:** Constant `O(1)` recurrent state = **`71.49 MiB`** total across all 40 recurrent slots (`f32`), **independent of context length**.
  - **10 full-attention layers** (`full_attention_interval = 4`, `head_count = 16`, `head_count_kv = 2`, `key_length = 256`, `value_length = 256`, sparse indexer `head_count = 4`, `key_length = 128`, `top_k = 2048`): Linear `O(n_ctx)` KV + indexer cache.
  - **1 draft MTP layer (`--spec-type draft-mtp`, `--spec-draft-n-max 4`):** Linear `O(n_ctx)` KV + indexer cache stored in **`f16`** (not quantized by `OLLAMA_KV_CACHE_TYPE`).
  - **Vision projector (`mmproj`):** Worst-case `1,134 MiB` on `CUDA0` (`248 MiB` compute + weights).

### Measured Baseline Allocation at `n_ctx = 412,160` (`q8_0` KV)
Directly from `journalctl -u ollama` (`09:03:46–09:03:55`):

| Component | `CUDA0` (RTX 4080 SUPER, 15,926 MiB) | `CUDA1` (RTX 5070, 11,772 MiB) | Host RAM (192,857 MiB) | Scales with `n_ctx`? |
|---|---:|---:|---:|---|
| Dense model weights (all 42 layers) | `~721 MiB` | `1,441 MiB` | `0 MiB` | No (fixed) |
| Offloaded MoE expert weights | `~8,377 MiB` (18 layers) | `~291 MiB` (1 layer) | `23,564 MiB` (22 layers) | Flexible (spills to RAM) |
| Main KV cache (10 full-attn layers, `q8_0`) | `2,138.28 MiB` | `2,138.28 MiB` | `0 MiB` | **Yes (`1,037.6 MiB / 100K`)** |
| Main sparse indexer K cache (10 layers, `q8_0`) | `534.57 MiB` | `534.57 MiB` | `0 MiB` | **Yes (`259.4 MiB / 100K`)** |
| Recurrent GDN state (`f32`) | `35.96 MiB` | `35.53 MiB` | `0 MiB` | No (`71.49 MiB` fixed) |
| Draft MTP KV + indexer (`f16`, 1 layer) | `0 MiB` | `1,006.25 MiB` | `0 MiB` | **Yes (`244.1 MiB / 100K`)** |
| Main + Draft compute buffers + `mmproj` | `~3,132 MiB` | `~2,451 MiB` | `253 MiB` | Nearly fixed (`-b 512 -ub 512`) |
| **Observed `nvidia-smi` Total** | **`15,294 MiB`** | **`8,272 MiB`** | **`~24 GiB`** | Combined GPU: **`23,566 MiB`** |

### Projected VRAM Across Target Context Lengths

Scaling factor from `412,160` → `1,048,576` is **`2.5441×`**. For `q4_0` vs `q8_0` KV cache, block byte ratio is `18 / 34 = 0.5294×` (draft MTP remains `f16`). Usable VRAM across both GPUs (accounting for `OLLAMA_GPU_OVERHEAD=1 GiB` per GPU and desktop Xorg ~300 MiB) is **`~25.0 GiB`** (`~14.2 GiB` on `CUDA0`, `~10.8 GiB` on `CUDA1`).

| Target `num_ctx` | KV Quant | Main KV + Idx | Draft KV + Idx (`f16`) | Total Context VRAM | Fixed Dense + Compute + `mmproj` | Minimum VRAM (0 MoE on GPU) | Remaining VRAM for MoE Experts | Assessment on `calisota` |
|---|---|---:|---:|---:|---:|---:|---:|---|
| `412,160` (current) | `q8_0` | `5.22 GiB` | `0.98 GiB` | **`6.20 GiB`** | `~8.1 GiB` | `~14.3 GiB` | **`~10.7 GiB`** (~19 MoE layers) | Baseline (`24–26 tok/s`, `~660 pp t/s`) |
| `524,288` (512K) | `q8_0` | `6.64 GiB` | `1.25 GiB` | **`7.89 GiB`** | `~8.1 GiB` | `~16.0 GiB` | **`~9.0 GiB`** (~16 MoE layers) | Very safe; minimal speed change |
| `786,432` (768K) | `q8_0` | `9.96 GiB` | `1.87 GiB` | **`11.83 GiB`** | `~8.1 GiB` | `~19.9 GiB` | **`~5.1 GiB`** (~9 MoE layers) | Cleanly fits both GPUs with `q8_0` precision |
| `1,048,576` (1M) | `q8_0` | `13.28 GiB` | `2.50 GiB` | **`15.78 GiB`** | `~8.1 GiB` | **`~23.9 GiB`** | **`~1.1 GiB`** (~2 MoE layers) | **Tight:** requires asymmetric 7/3 full-attn split (`CUDA0`/`CUDA1`) to avoid spilling KV to CPU; noticeable tok/s drop as ~17 more MoE layers move to DDR5 |
| **`1,048,576` (1M)** | **`q4_0`** | **`7.03 GiB`** | **`2.50 GiB`** | **`9.53 GiB`** | `~8.1 GiB` | **`~17.6 GiB`** | **`~7.4 GiB`** (~13–14 MoE layers) | **Best balance for true 1M:** keeps all KV + dense + ~13–14 MoE layers on GPU; RTX 5070 stays safely under `11.5 GiB` |

### Note on Prompt Cache RAM Limit (`8,192 MiB`)
At `1,048,576` tokens, a full saved prompt state is ~`16.5 GiB` (`q8_0`) or ~`10.2 GiB` (`q4_0`) — both exceed `llama-server`'s default `8,192 MiB` RAM prompt cache limit. As long as Hermes sends a single append-only session to slot 0 (`OLLAMA_NUM_PARALLEL=1`) without concurrent interleaved requests, **in-slot KV reuse works at 98–100% regardless of the RAM prompt cache limit**. However, interleaving a second request (e.g., `bg-review` or another client) against the same model will evict the active slot and fail to save it to RAM cache.
