# Addendum 23: Empirical Ollama `0.40.21` + `qwen4:1m` Throughput Analysis & A/B Tuning (`+77%` 98K Prefill)

- **Host:** `calisota` (`Ubuntu 24.04.5 LTS`, kernel `6.8.0-155-generic`, AMD Ryzen 9 7950X3D 16C/32T AVX-512, 188 GiB DDR5 `4×48 GB` @ `3600 MT/s`, RTX 4080 SUPER 16 GB PCIe 4.0 x16 + RTX 5070 12 GB PCIe 4.0 x4)
- **Timestamp:** `2026-12-17 03:26–03:44 CST` (Unix `1797499591`)
- **Backup Created:** `/etc/systemd/system/ollama.service.d/override.conf.bak-1797499591`
- **Final State:** **VERIFIED & PERSISTED** — Switched to `LLAMA_ARG_LOAD_MODE=none` (AVX-512 repacking), `LLAMA_ARG_MMPROJ_OFFLOAD=0`, `LLAMA_ARG_FIT_TARGET=800,512`, `LLAMA_ARG_THREADS=12` / `LLAMA_ARG_THREADS_BATCH=16`, and persistent `amd-pstate-epp` `performance` governor ([cpu-performance-epp.service](cpu-performance-epp.service)). Real 97,942-token Hermes prompt prefill jumped from **`~445 tok/s -> 794.8 tok/s` (`+77%`, cutting prefill time from `~220s -> 123.2s`)**, and short prompt prefill rose **`502.1 -> 705.4 tok/s` (`+40.5%`)**.

---

## 1. Baseline Bottleneck Telemetry (`qwen4:1m`, `1,048,576` Context)

![bottleneck anatomy](../diagrams/23_addendum_ollama_qwen4_throughput_tuning/01_bottleneck_anatomy.svg)

| Subsystem | Baseline Measurement | Bottleneck Mechanism |
|---|---|---|
| **GPU 0 (RTX 4080 SUPER, 16 GB, PCIe 4.0 x16)** | `15,491 / 16,376 MiB` (`26%` util, `69 W`) | Held 40 dense layers (`2.30 GiB`) + all `7.27 GiB` KV/indexer + `4.07 GiB` compute + **`1.13 GiB` unused CLIP `mmproj`** |
| **GPU 1 (RTX 5070, 12 GB, PCIe 4.0 x4)** | `6,262 / 12,227 MiB` (`8%` util, `44 W`) | Layer 39 (full attention) hit the `11,552 MiB` fit cliff -> dropped to 2 layers, leaving **`~4.8–5.7 GiB` empty** |
| **Host RAM (`4×48 GB` Crucial DDR5-5600)** | **`3600 MT/s`** (`57.6 GB/s` peak) | `58%` of weights (`30.8 GiB`, `39/41` MoE layers) stream across `3600 MT/s` DDR5 every step (AM5 4-DIMM JEDEC fallback) |
| **Loader (`mmap`)** | `113` `CPU_Mapped` buffers, `0` repacked | `mmap` disabled Zen 4 AVX-512 weight repacking (`REPACK = 1` unused); `llama-server` explicitly logged `--load-mode none` hint |
| **CPU P-State / Governor** | `powersave` / `balance_performance` (`81%` MHz) | Added ramp latency on every 50 ms GPU↔CPU sync barrier |
| **`override.conf` Hygiene** | Dead `OLLAMA_NUM_GPU=2` + stacked `OLLAMA_GPU_OVERHEAD=1G` | Stacked `1 GiB` overhead on top of `LLAMA_ARG_FIT_TARGET`, pushing `CUDA1` target from `512 -> 1,621 MiB` |

---

## 2. Empirical A/B Benchmark Results

![A/B benchmark results](../diagrams/23_addendum_ollama_qwen4_throughput_tuning/02_ab_benchmark_results.svg)

All controlled benchmarks ran against `qwen4:1m` (`1,048,576` ctx, `think: false`, `seed: 42`, `temperature: 0`, `1,272`-token prompt, `320`-token output):

| Variant | Short PP (`1,272` tok) | Live 98K PP (Hermes) | TG (`320` tok) | `CUDA0` Used / Free | Verdict |
|---|---:|---:|---:|---:|---|
| **Baseline** (`mmap`, GPU `mmproj`, `FIT=1536,512` + `OVERHEAD=1G`, `powersave`, 16T) | `502.1 tok/s` | `~445 tok/s` | `47.08 tok/s` | `15,491 / 885 MiB` | Baseline |
| **Stage 1** (`load-mode=none` + `mmproj-offload=0` + `FIT=1024,512` + `performance` EPP + 16T) | `689.3 tok/s` (`+37.3%`) | — | `45.89 tok/s` | `14,597 / 1,331 MiB` | `+37%` PP, `+450 MiB` 4080S headroom |
| **Stage 2A** (`MOE_CACHE=4096`, `cpu_share=0.0`) | `493.8 tok/s` | `627.7 tok/s` | `31.23 tok/s` (`21.3` @98K) | `14,027 / 1,900 MiB` | **Rejected** — PCIe upload thrash + evicted 16 layers |
| **Stage 2B** (`OVERRIDE_TENSOR=...=CUDA1`) | *(exit 1)* | — | — | — | **Rejected** — env parsed before dynamic CUDA backend loads (`Available buffer types: CPU`) |
| **Stage 2C** (`MOE_CACHE=3072`, `cpu_share=1.0`) | `532.9 tok/s` | — | `36.48 tok/s` | `14,645 / 1,283 MiB` | **Rejected** — `moe-cache` allocated on `CUDA0`, evicted 16 dense layers (`40 -> 24`) |
| **Stage 2E** (`load-mode=none` + `mmproj-offload=0` + `FIT=800,512` + `performance` EPP + **16T**) | `701.1 tok/s` (`+39.6%`) | **`794.8 tok/s` (`+77%`)** | `45.74 tok/s` | `15,038 / 890 MiB` | Strong PP, `98K` prefill cut `~220s -> 123.2s` |
| **Stage 2D (Winner)** (same as 2E + **`THREADS=12 / THREADS_BATCH=16`**) | **`705.4 tok/s` (`+40.5%`)** | — | **`47.55 tok/s` (`+4.0%` vs 16T)** | `15,148 / 779 MiB` | **Applied & Persisted** — best PP & best TG |

### Why Negative A/B Findings Matter
1. **`LLAMA_ARG_MOE_CACHE_MIB` regressed decode on asymmetric 16 GB + 12 GB GPUs:** `llama-server` splits the MoE cache proportionally to layer counts (`40:2`), placing `3,070 MiB` onto `CUDA0` instead of `CUDA1`'s idle `5.5 GiB` — kicking 16 dense attention/GDN layers off `CUDA0` onto CPU.
2. **`LLAMA_ARG_OVERRIDE_TENSOR=...=CUDA1` fails in Ollama's dynamic `llama-server`:** Environment tensor overrides are validated before dynamic CUDA backend plugins register, so only `CPU` is recognized at env-parse time.
3. **Ollama's CLI `-b 512 -ub 512` overrides `LLAMA_ARG_BATCH`/`UBATCH`:** Batch size cannot be raised via env vars in Ollama `0.40.21`.
4. **12 decode threads beat 16 on dual-CCD 7950X3D:** `LLAMA_ARG_THREADS=12` / `LLAMA_ARG_THREADS_BATCH=16` gained `+4.0%` TG (`47.55` vs `45.74 tok/s`) by lowering cross-CCD Infinity Fabric synchronization overhead while retaining all 16 physical cores for prompt prefill.

---

## 3. Applied Configuration & Next Hardware Headroom

![final config and DDR5 headroom](../diagrams/23_addendum_ollama_qwen4_throughput_tuning/03_final_config_and_ddr5_headroom.svg)

### Files Included in This Subfolder
- [override.conf](override.conf) — Final verified `/etc/systemd/system/ollama.service.d/override.conf`
- [cpu-performance-epp.service](cpu-performance-epp.service) — Persistent `/etc/systemd/system/cpu-performance-epp.service` (`scaling_governor=performance`, `energy_performance_preference=performance`)

### Biggest Remaining Decode Lever (BIOS / Hardware)
With software overhead removed, single-token decode (`~47.5 tok/s` short / `~40–42 tok/s` at 98K) is cleanly bounded by **4-DIMM DDR5 @ `3600 MT/s` (`57.6 GB/s` peak)**:
- Raising DDR5 in BIOS from `3600 MT/s` -> **`4800–5200 MT/s`** (`+33% to +44%` RAM bandwidth) projects **`~60–68+ tok/s`** TG at full 1M context.
- Using **`qwen4:512k`** (or a `256k` alias) for typical `< 500K` sessions halves/quarters the `9.8 GiB` KV footprint, shifting `10–16` additional full MoE layers onto GPU.

---

## 4. Rollback

```bash
sudo cp -p /etc/systemd/system/ollama.service.d/override.conf.bak-1797499591 /etc/systemd/system/ollama.service.d/override.conf
sudo systemctl disable --now cpu-performance-epp.service
sudo rm -f /etc/systemd/system/cpu-performance-epp.service
sudo systemctl daemon-reload
sudo systemctl restart ollama.service
```
