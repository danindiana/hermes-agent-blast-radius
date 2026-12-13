# Upstream Issue & PR — `NousResearch/hermes-agent`

- **Filed Issue:** https://github.com/NousResearch/hermes-agent/issues/169436
- **Companion PR:** https://github.com/NousResearch/hermes-agent/pull/169437 (`danindiana:fix/ollama-serving-context-length` → `NousResearch:main`)

**Title:**
`[Bug]: Ollama /api/show parser ignores serving_context_length and fails on scientific-notation num_ctx (e.g. 1.048576e+06)`

---

## Issue Body

### Bug Description

`agent/model_metadata.py:_ollama_show_context()` has two related parsing gaps against Ollama 0.40+ `/api/show` payloads that cause Hermes Agent to disagree with Ollama's actual served context window on local models:

1. **`serving_context_length` is ignored:** When a local Ollama model has no explicit `PARAMETER num_ctx` in its Modelfile, Ollama applies `OLLAMA_CONTEXT_LENGTH` (e.g., `412000`) and truthfully reports `"serving_context_length": 412000` at the top level of `/api/show`. Because `_ollama_show_context()` checks only `parameters.num_ctx` and `model_info.*.context_length`, Hermes falls back to the GGUF training max (e.g., `1048576` on `qwen4:latest`), caching and displaying `1,048,576` while Ollama's `llama-server` is actually capped at `412,000` (`n_ctx_slot = 412,160`).
   - Because Ollama's OpenAI-compatible `/v1/chat/completions` endpoint ignores `extra_body.options.num_ctx`, Hermes cannot raise the runtime slot size over `/v1`.
   - Once the conversation exceeds `serving_context_length`, Ollama silently front-truncates messages right after the system prompt. On hybrid recurrent models (like `qwen4exp` with 31 GDN recurrent layers + 10 full-attention layers), front-truncation invalidates all rolling recurrent checkpoints and forces a **10-minute full cold re-prefill on every subsequent turn** while silently dropping early context.

2. **Scientific-notation `num_ctx` (`>= 1,000,000`) raises `ValueError`:** When a user explicitly creates a 1M-context Modelfile (`PARAMETER num_ctx 1048576`), Ollama's `/api/show` formats the parameter in scientific notation:
   ```text
   num_ctx                        1.048576e+06
   ```
   `_num_ctx()` executes `int(parts[-1])`, which raises `ValueError: invalid literal for int() with base 10: '1.048576e+06'` and silently skips the Modelfile's `num_ctx` line.

### Steps to Reproduce

1. Run Ollama `0.40.21` with `OLLAMA_CONTEXT_LENGTH=412000` (lower than a 1M model's GGUF training max) and `qwen4:latest` (no `PARAMETER num_ctx`).
2. Call `POST http://localhost:11434/api/show` with `{"name": "qwen4:latest"}`:
   - `serving_context_length` is `412000`
   - `model_info["qwen4exp.context_length"]` is `1048576`
   - `parameters` has no `num_ctx` line
3. Call `query_ollama_num_ctx("qwen4:latest", "http://localhost:11434/v1")` / `_query_local_context_length("qwen4:latest", "http://localhost:11434/v1")`:
   - **Actual:** returns `1048576`
   - **Expected:** returns `412000` (matches `serving_context_length`)
4. Create a Modelfile with `FROM qwen4:latest` and `PARAMETER num_ctx 1048576` (`ollama create qwen4:1m -f Modelfile`):
   - `/api/show` returns `parameters` containing `num_ctx                        1.048576e+06`
   - `_num_ctx()` raises `ValueError` on `int("1.048576e+06")` and skips it (only accidentally succeeding if GGUF max happens to match; fails whenever a user pins e.g. `1000000` on a `2097152`-max model).

### Suggested Fix

In `agent/model_metadata.py:_ollama_show_context()`:
- Parse `parameters.num_ctx` via `float(parts[-1])` (accepting positive integral values `val > 0 and val == int(val)` so `1.048576e+06` parses cleanly to `1048576`).
- Add a `_serving_ctx()` reader for top-level `data.get("serving_context_length")` between `_num_ctx` and `_gguf` when `not gguf_first` (preserving `gguf_first` behavior for hosted Ollama endpoints).

```diff
--- a/agent/model_metadata.py
+++ b/agent/model_metadata.py
@@ -576,21 +576,29 @@ def _longest_key_match(table: dict[str, int], model_lower: str) -> Optional[tupl
 
 def _ollama_show_context(data: dict[str, Any], *, gguf_first: bool, minimum: Optional[int] = None) -> Optional[int]:
     """Context length from an Ollama ``/api/show`` payload. ``parameters.num_ctx`` is the RUNTIME
-    window (Modelfile override), ``model_info.*.context_length`` the GGUF training max. Local users
-    control num_ctx (prefer it); hosted operators may cap it arbitrarily (``gguf_first``)."""
+    window (Modelfile override), ``serving_context_length`` is Ollama's effective served window
+    (incorporating ``OLLAMA_CONTEXT_LENGTH``), and ``model_info.*.context_length`` is the GGUF
+    training max. Local users control num_ctx/serving window (prefer them); hosted operators may
+    cap them arbitrarily (``gguf_first``)."""
     def _num_ctx():
         for line in data.get("parameters", "").split("\n"):
             parts = line.strip().split()
             if "num_ctx" in line and len(parts) >= 2:
                 try:
-                    yield int(parts[-1])
-                except ValueError:
+                    val = float(parts[-1])
+                    if val > 0 and val == int(val):
+                        yield int(val)
+                except (ValueError, OverflowError):
                     continue
+    def _serving_ctx():
+        val = data.get("serving_context_length")
+        if isinstance(val, (int, float)) and not isinstance(val, bool) and val > 0:
+            yield int(val)
     def _gguf():
         for key, value in data.get("model_info", {}).items():
             if "context_length" in key and isinstance(value, (int, float)):
                 yield int(value)
-    for reader in ((_gguf, _num_ctx) if gguf_first else (_num_ctx, _gguf)):
+    for reader in ((_gguf, _num_ctx) if gguf_first else (_num_ctx, _serving_ctx, _gguf)):
         for ctx in reader():
             if minimum is None or ctx >= minimum:
                 return ctx
```

### Verification

Tested locally against Ollama `0.40.21` (`http://localhost:11434/v1`) and with two new unit tests in `tests/agent/test_ollama_num_ctx.py`:
- `query_ollama_num_ctx("qwen4:latest", "http://localhost:11434/v1")` → `412000` (previously `1048576`)
- `query_ollama_num_ctx("qwen4:1m", "http://localhost:11434/v1")` → `1048576` (parsed from `num_ctx 1.048576e+06` and `serving_context_length: 1048576`)
- Full technical post-mortem & diagrams: https://github.com/danindiana/hermes-agent-blast-radius/tree/main/qwen4-400k-context-wall

### Environment
- Hermes Agent (main, Python 3.14.9)
- Ollama `0.40.21` (`llamacpp` runner) on Ubuntu 24.04.5 LTS
- Provider: `custom` (`http://localhost:11434/v1`)
- Model: `qwen4:latest` (`qwen4exp`, `1,048,576` native context)
