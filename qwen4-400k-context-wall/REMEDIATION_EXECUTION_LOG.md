# Remediation Execution Log — `qwen4:1m` 1M Context & Hermes Fixes

- **Executed:** `2026-12-13 14:06–14:09 CST`
- **Host:** `calisota`
- **Session Folder:** `calisota_1797191889_qwen4-400k-context-wall_20261213`

---

## 1. Actions Executed & Backups Created

| Step | Target | Backup Path | Change Applied |
|---|---|---|---|
| **0. Flush Ollama** | `ollama.service` | — | Stopped `ollama.service` to flush the stalled `llama-server` (`PID 75575`, `-c 412000`) cleanly (`inactive`, 0 lingering `llama-server` processes). |
| **1. Ollama KV Quant** | `/etc/systemd/system/ollama.service.d/override.conf` | `/etc/systemd/system/ollama.service.d/override.conf.bak.1797192388` | Changed `OLLAMA_KV_CACHE_TYPE=q8_0` → `OLLAMA_KV_CACHE_TYPE=q4_0` (keeps `OLLAMA_CONTEXT_LENGTH=412000` for other models while giving `qwen4:1m` ~8.5 GiB dual-GPU VRAM headroom at 1M context); ran `systemctl daemon-reload && systemctl start ollama.service`. |
| **2. Create `qwen4:1m`** | Ollama model `qwen4:1m` (`b1cdd6564783`) | Shares blobs with `qwen4:latest` | `ollama create qwen4:1m` with `FROM qwen4:latest` + `PARAMETER num_ctx 1048576`. Verified `/api/show` reports `serving_context_length: 1048576` and `num_ctx 1.048576e+06`. |
| **3. Hermes `config.yaml`** | `/home/smduck/.hermes/config.yaml` | `/home/smduck/.hermes/config.yaml.bak-1797192425` | Removed stale `model.context_length: 262144` pin (so per-model `/api/show` detection governs each model) and raised `agent.max_turns: 90` → `200` (preventing premature summary nudges that strip historical reasoning and invalidate hybrid KV caches). Preserved user's intentional `compression.enabled: false`. |
| **4. Hermes Metadata Patch** | `/home/smduck/.hermes/hermes-agent/agent/model_metadata.py` (`_ollama_show_context`) & `tests/agent/test_ollama_num_ctx.py` | Tracked cleanly in `git` (`~/.hermes/hermes-agent`) | 1) Added `_serving_ctx()` to honor Ollama 0.40+'s `serving_context_length` before falling back to GGUF max when `not gguf_first`.<br>2) Fixed `_num_ctx()` to parse Ollama's scientific notation for `num_ctx >= 1e6` (`1.048576e+06` previously raised `ValueError` on `int()`!).<br>3) Added two unit tests covering both behaviors. |
| **5. Stale Probe Caches** | `/home/smduck/.hermes/context_length_cache.yaml` & `/home/smduck/.hermes/cache/local_endpoint_probes.json` | `/home/smduck/.hermes/context_length_cache.yaml.bak-1797192425` | Updated `qwen4:latest@http://localhost:11434/v1` from `1048576` → `412000`, added `qwen4:1m@http://localhost:11434/v1: 1048576`, and cleared stale `local_endpoint_probes.json` so live probes refresh cleanly. |

---

## 2. Bonus Bug Discovered During Execution

While verifying `ollama create qwen4:1m`, Ollama's `/api/show` formatted `PARAMETER num_ctx 1048576` in scientific notation:

```text
num_ctx                        1.048576e+06
```

In Hermes's original `_ollama_show_context()` (`agent/model_metadata.py:586`), `int(parts[-1])` raised `ValueError` on `"1.048576e+06"`, silently skipping the Modelfile `num_ctx` line. Fixing it to validate via `float(parts[-1])` (requiring `val > 0 and val == int(val)`) alongside reading `serving_context_length` closed both gaps permanently.

---

## 3. Live Verification Results

### A. `qwen4:1m` Loaded at True `1,048,576` Context (100% GPU KV Cache, Zero CPU Spill)

Warm-load test via `POST http://localhost:11434/v1/chat/completions` (`model: "qwen4:1m"`, `max_tokens: 4`) succeeded cleanly:

- **`llama-server` command line (`14:08:42`):**
  ```text
  /usr/local/lib/ollama/llama-server ... -c 1048576 -np 1 ... --spec-type draft-mtp --spec-draft-n-max 4 --spec-draft-backend-sampling --cache-type-k q4_0 --cache-type-v q4_0 --flash-attn on -b 512 -ub 512
  ```
- **Context & offload verification (`14:08:45–46`):**
  - `llama_context: n_ctx = 1048576`, `n_ctx_seq = 1048576` (**no** `< n_ctx_train` truncation warning)
  - `load_tensors: offloaded 42/42 layers to GPU`
  - **Main KV cache (`CUDA0`, `q4_0`, 10 layers, 1,048,576 cells):** `5,760.00 MiB` (`K: 2,880.00 MiB, V: 2,880.00 MiB`)
  - **Main sparse indexer (`CUDA0`, `q4_0`, 10 layers, 1,048,576 cells):** `1,440.00 MiB`
  - **Recurrent GDN state (`CUDA0`, `f32`, 40 layers):** `71.49 MiB`
  - **Draft MTP KV + indexer (`CUDA1`, `f16`, 1 layer, 1,048,576 cells):** `2,048.00 MiB` + `512.00 MiB` = `2,560.00 MiB`
  - **CPU KV buffers:** **None (0 MiB)**
- **`ollama ps`:**
  ```text
  NAME        ID              SIZE      PROCESSOR    CONTEXT    RUNNER      UNTIL
  qwen4:1m    b1cdd6564783    9.0 GB    100% GPU     1048576    llamacpp    59 minutes from now
  ```
- **`nvidia-smi` (during live 1M load):**
  - GPU 0 (`RTX 4080 SUPER`): **`14,331 MiB / 16,376 MiB`** (`2,045 MiB` headroom, `46°C`)
  - GPU 1 (`RTX 5070`): **`5,777 MiB / 12,227 MiB`** (`6,450 MiB` headroom, `43°C`)

### B. Hermes Live Context Resolution Verification

Verified using Hermes's runtime Python (`python-3.14.9`) against live `http://localhost:11434/v1`:

```text
query_ollama_num_ctx(qwen4:latest):          412000
query_ollama_num_ctx(qwen4:1m):              1048576
_query_local_context_length(qwen4:latest):   412000
_query_local_context_length(qwen4:1m):       1048576
get_model_context_length(qwen4:latest):      412000
get_model_context_length(qwen4:1m):          1048576
```

Unit tests in `tests/agent/test_ollama_num_ctx.py` (including both new tests) and all tests in `tests/agent/test_model_metadata_local_ctx.py` passed (`49 passed`; the 6 agent-init tests in `test_ollama_num_ctx.py` only errored due to the legacy Python 3.11 test venv's `home_io_guard.py` reading `~/.hermes/manifest.json` unrelated to `model_metadata.py`).

### C. Live Session & Residual `bg-review` Note

- Both Hermes processes (`PID 2345` gateway, `PID 72035` CLI) remained alive and healthy; session `local-946ecf9cad3ec81ebff5089bcdface66ca73cd31f0c55de82ee3f168bd3659ca` cleanly completed its `max_turns` summary (`327` messages persisted in `~/.hermes/state.db`).
- **Residual background thread observed at `14:09:04`:** The pre-existing `bg-review` thread inside the running Hermes gateway (`PID 2345`) retried its post-turn background review against `qwen4:latest` (`auto-recovery cycle 2/5`), temporarily evicting `qwen4:1m` to reload `qwen4:latest`.
- **To finish switching your live Hermes session onto `qwen4:1m` (and load the patched `model_metadata.py` + `config.yaml` into the running gateway):**
  1. In your Hermes CLI terminal, switch model with `/model qwen4:1m` (or restart the gateway/CLI via `hermes gateway restart` and `hermes --resume local-946ecf9cad3ec81ebff5089bcdface66ca73cd31f0c55de82ee3f168bd3659ca` to also cancel the stale `bg-review` thread and pick up `max_turns: 200` + the `model_metadata.py` patch immediately).

---

## 4. Rollback Commands (If Ever Needed)

```bash
# Restore Ollama q8_0 KV cache
sudo cp /etc/systemd/system/ollama.service.d/override.conf.bak.1797192388 \
        /etc/systemd/system/ollama.service.d/override.conf
sudo systemctl daemon-reload && sudo systemctl restart ollama.service

# Remove qwen4:1m alias (optional)
ollama rm qwen4:1m

# Restore Hermes config & caches
cp ~/.hermes/config.yaml.bak-1797192425 ~/.hermes/config.yaml
cp ~/.hermes/context_length_cache.yaml.bak-1797192425 ~/.hermes/context_length_cache.yaml
git -C ~/.hermes/hermes-agent checkout -- agent/model_metadata.py tests/agent/test_ollama_num_ctx.py
```
