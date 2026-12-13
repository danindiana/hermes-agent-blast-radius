# Remediation Plan & Fix Options — `qwen4:latest` 1M Context on `calisota`

> **Safety Note:** Wait for the currently in-flight Hermes summary request (`task 180351`, `227,725` tokens) to finish and return control to the prompt before restarting Ollama or switching models. All session history is persisted in `~/.hermes/state.db` and will survive cleanly.

---

## 1. Recommended Ollama Fixes (Choose One Strategy)

### Option A (Recommended): Create a Per-Model `qwen4:1m` Alias (Matches Existing `calisota` Pattern)

You already use per-context Modelfile tags (`nemotron-3.5-lightning:1m`, `nemotron-3.5-lightning:475k`, `nanbeige4.3:33b-256k`, `gemma4:31b-100k`). Defining a dedicated `qwen4:1m` alias avoids raising the global default for other 1M-capable models (`nemotron-3.5-super:latest`, `nemotron-3.5-lightning:latest`) while giving `qwen4` a true 1M window **and** exposing `PARAMETER num_ctx 1048576` on `/api/show` so Hermes detects it natively.

#### Option A1 — True 1M + Best Speed/VRAM Balance (`qwen4:1m` + `OLLAMA_KV_CACHE_TYPE=q4_0`)
- **Why:** Reduces 1M KV+indexer VRAM from `15.78 GiB` (`q8_0`) to **`9.53 GiB`** (`q4_0`), keeping **~13–14 MoE layers on GPU** and keeping RTX 5070 (`CUDA1`, 11.77 GiB) comfortably below its VRAM ceiling.
- **Tradeoff:** `OLLAMA_KV_CACHE_TYPE=q4_0` is daemon-wide (applies to all Ollama models) and has slightly lower KV quantization precision than `q8_0`.

```bash
# 1. Create the 1M Modelfile alias (zero disk duplication — shares blobs with qwen4:latest)
cat <<'EOF' > /tmp/Modelfile.qwen4-1m
FROM qwen4:latest
PARAMETER num_ctx 1048576
EOF
ollama create qwen4:1m -f /tmp/Modelfile.qwen4-1m
rm /tmp/Modelfile.qwen4-1m

# 2. (After current Hermes turn finishes) Switch KV cache quant to q4_0 with backup
sudo cp /etc/systemd/system/ollama.service.d/override.conf \
        /etc/systemd/system/ollama.service.d/override.conf.bak.$(date +%s)
sudo sed -i 's/OLLAMA_KV_CACHE_TYPE=q8_0/OLLAMA_KV_CACHE_TYPE=q4_0/' \
        /etc/systemd/system/ollama.service.d/override.conf
sudo systemctl daemon-reload
sudo systemctl restart ollama
```

#### Option A2 — True 1M Keeping `q8_0` KV Precision (`qwen4:1m`, No Ollama Restart Needed!)
- **Why:** Preserves `q8_0` KV cache quality across all models and requires **zero `ollama.service` edits or restarts**.
- **Tradeoff:** Tight VRAM (~`23.9 GiB` / `25.0 GiB` usable), leaving only ~2 MoE layers on GPU (most MoE experts run from 188 GiB DDR5 RAM, lowering decode tok/s), and must be verified in `journalctl -u ollama` to confirm `llama-server` does not spill KV buffers to Host CPU.

```bash
cat <<'EOF' > /tmp/Modelfile.qwen4-1m
FROM qwen4:latest
PARAMETER num_ctx 1048576
EOF
ollama create qwen4:1m -f /tmp/Modelfile.qwen4-1m
rm /tmp/Modelfile.qwen4-1m
```

#### Option A3 — `qwen4:768k` Keeping `q8_0` (High-Precision Sweet Spot, No Restart Needed)
- **Why:** If Option A2 (`q8_0` at 1M) feels too slow or spills KV to CPU, `786432` (768K) fits cleanly in both GPUs at `q8_0` (`11.83 GiB` KV) while keeping ~9 MoE layers on GPU and nearly doubling your current 412K wall.

```bash
cat <<'EOF' > /tmp/Modelfile.qwen4-768k
FROM qwen4:latest
PARAMETER num_ctx 786432
EOF
ollama create qwen4:768k -f /tmp/Modelfile.qwen4-768k
rm /tmp/Modelfile.qwen4-768k
```

---

### Option B: Raise Global `OLLAMA_CONTEXT_LENGTH` in `override.conf`

If you want `qwen4:latest` itself (without using a `:1m` tag) to serve 1M tokens:

```bash
sudo cp /etc/systemd/system/ollama.service.d/override.conf \
        /etc/systemd/system/ollama.service.d/override.conf.bak.$(date +%s)
sudo sed -i 's/OLLAMA_CONTEXT_LENGTH=412000/OLLAMA_CONTEXT_LENGTH=1048576/' \
        /etc/systemd/system/ollama.service.d/override.conf
# Optional (recommended at 1M for VRAM headroom):
# sudo sed -i 's/OLLAMA_KV_CACHE_TYPE=q8_0/OLLAMA_KV_CACHE_TYPE=q4_0/' \
#         /etc/systemd/system/ollama.service.d/override.conf
sudo systemctl daemon-reload
sudo systemctl restart ollama
```

> **Caveat:** Any other 1M-capable model loaded without a Modelfile `num_ctx` (such as `nemotron-3.5-super:latest` or `nemotron-3.5-lightning:latest`) will also attempt to allocate a 1M context window on load.

---

## 2. Rescuing the Currently Running Hermes Session

Your active session (`local-946ecf9cad3ec81ebff5089bcdface66ca73cd31f0c55de82ee3f168bd3659ca`) is safely persisted in `~/.hermes/state.db`.

1. Wait for `task 180351` (the `max_turns: 90` summary) to finish in the Hermes terminal.
2. Create `qwen4:1m` (Option A1 or A2) or update `override.conf` + restart Ollama (Option B).
3. In the running Hermes CLI session:
   - If using Option A (`qwen4:1m`): run `/model qwen4:1m` (Hermes will probe `/api/show`, see `num_ctx 1048576`, and load `qwen4:1m` on the next message).
   - If using Option B (`qwen4:latest`): just send your next message after `systemctl restart ollama` — Ollama will load `qwen4:latest` with `-c 1048576`.
4. Note that the *first* turn on the newly loaded model will pay one cold prefill of ~230K tokens (~5.5 min, because historical reasoning was stripped at the Turn 1 boundary), after which subsequent turns will resume 98–100% KV cache reuse all the way up to 1M tokens.

---

## 3. Hermes Configuration & Code Improvements

### A. Clean Up `~/.hermes/config.yaml`
1. **Remove or align `model.context_length: 262144` (line 5):**
   - Currently pinned for `nanbeige4.3:33b-256k`. If you switch `model.default` to `qwen4:1m` or `qwen4:latest`, leaving `context_length: 262144` will clamp Hermes's compressor and `_ollama_num_ctx` to `262,144`. Remove `model.context_length` so per-model `/api/show` detection governs each model.
2. **Consider enabling `compression.enabled: true` (line 100)** with `threshold: 0.85`–`0.92`:
   - Gives Hermes a clean LLM compaction safety net *before* ever hitting Ollama's hard truncation boundary (which destroys hybrid recurrent KV caches).
3. **Review `agent.max_turns: 90` (line 11):**
   - For long autonomous research sessions (like DNSM Phase II), raising `agent.max_turns` (e.g. `150`–`200`) avoids premature `handle_max_iterations()` user nudges that strip historical reasoning and invalidate the `llama-server` KV prefix mid-task.

### B. Proposed Hermes Agent Bugfix (`agent/model_metadata.py`)

To prevent Hermes from ever disagreeing with Ollama's actual served context window again when `OLLAMA_CONTEXT_LENGTH` is lower than the GGUF training max, update `_ollama_show_context()` in `/home/smduck/.hermes/hermes-agent/agent/model_metadata.py:577-597` to read Ollama 0.40+'s `serving_context_length` before falling back to GGUF max:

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
    def _serving_ctx():
        val = data.get("serving_context_length")
        if isinstance(val, (int, float)) and val > 0:
            yield int(val)
    def _gguf():
        for key, value in data.get("model_info", {}).items():
            if "context_length" in key and isinstance(value, (int, float)):
                yield int(value)
    readers = (_gguf, _num_ctx) if gguf_first else (_num_ctx, _serving_ctx, _gguf)
    for reader in readers:
        for ctx in reader():
            if minimum is None or ctx >= minimum:
                return ctx
    return None
```

*(Note: After any change to Ollama's served window for an existing model tag, also remove or update that model's stale entry in `~/.hermes/context_length_cache.yaml`.)*

---

## 4. Verification Checklist (After Applying a Fix)

Run these commands after loading `qwen4:1m` (or `qwen4:latest` under Option B):

```bash
# 1. Confirm Ollama reports serving_context_length = 1048576
curl -s http://localhost:11434/api/show -d '{"name":"qwen4:1m"}' \
  | python3 -c 'import sys,json; d=json.load(sys.stdin); print("serving_context_length:", d.get("serving_context_length")); print("parameters:\n", d.get("parameters"))'

# 2. Trigger a lightweight load and inspect ollama ps (verify CONTEXT = 1048576)
ollama ps

# 3. Verify llama-server KV cache placement (ensure NO KV buffers spilled to Host CPU!)
journalctl -u ollama -n 150 --no-pager \
  | grep -E "starting llama-server|n_ctx|llama_kv_cache|common_params_fit_impl.*(CUDA0|CUDA1)"

# 4. Check GPU VRAM headroom and temperatures
nvidia-smi
```

**Success criteria:**
- `ollama ps` shows `CONTEXT = 1048576` (or `786432` for Option A3).
- `journalctl -u ollama` shows `llama_context: n_ctx = 1048576` with **all** `llama_kv_cache` buffers on `CUDA0` and `CUDA1` (zero `CPU` KV buffer lines).
- `llama_context: n_ctx_seq (...) < n_ctx_train (1048576)` warning is gone (for 1M).
- `nvidia-smi` shows comfortable headroom on both GPUs (`< 15.5 GiB` on RTX 4080 SUPER, `< 11.5 GiB` on RTX 5070).
