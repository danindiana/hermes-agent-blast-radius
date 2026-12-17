# Addendum 22: Fixing Hermes Docker Sandbox Exit `125` (`nvidia-container-cli` eBPF Error) via Native NVIDIA CDI

- **Host:** `calisota` (`Ubuntu 24.04.5 LTS`, kernel `6.8.0-155-generic`, `docker.io 29.1.3`, `runc 1.3.4`, `nvidia-container-toolkit 1.20.3-1`, NVIDIA `580.196.11` open kernel driver)
- **Timestamp:** `2026-12-17 03:16:22 CST` (Unix `1797498982`)
- **Config Backup:** `/home/smduck/.hermes/config.yaml.bak-1797498982` (`0600`)
- **Final State:** **FIXED & VERIFIED LIVE** — Replaced legacy `--gpus=all` + 5 manual `--device=/dev/nvidia*` flags in `~/.hermes/config.yaml` with Docker's native CDI flag `--device=nvidia.com/gpu=all`. Both GPUs (`RTX 4080 SUPER` + `RTX 5070`) are accessible inside the Hermes sandbox while keeping `net.core.bpf_jit_harden = 2`, cgroup v2 device isolation, seccomp (`seccomp-hermes-net.json`), and `hermes-sbx` intact — with zero Docker daemon restart.

---

## Symptom

Every Hermes `terminal` and `write_file` call failed at container creation with Docker exit `125`:
```text
subprocess.CalledProcessError: Command '['/usr/bin/docker', 'run', '-d', ..., '--gpus=all', '--device=/dev/nvidia0', ..., 'hermes-sandbox:net', 'sleep', 'infinity']' returned non-zero exit status 125.
```

---

## Root Cause

![docker exit 125 eBPF failure](../diagrams/22_addendum_nvidia_cdi_bpf_sandbox_fix/01_exit_125_ebpf_failure.svg)

Running the exact Hermes `docker run` command directly captured the daemon's `stderr`:
```text
docker: Error response from daemon: failed to create task for container: failed to create shim task: OCI runtime create failed: runc create failed: unable to start container process: error during container init: error running prestart hook #0: exit status 1, stdout: , stderr: Auto-detected mode as 'legacy'
nvidia-container-cli: mount error: failed to add device rules: unable to generate new device filter program from existing programs: unable to create new device filters program: load program: invalid argument: last insn is not an exit or jmp
processed 0 insns (limit 1000000) max_states_per_insn 0 total_states 0 peak_states 0 mark_read 0
```

### Why It Happened
1. `calisota` enforces `net.core.bpf_jit_harden = 2` (and `kernel.unprivileged_bpf_disabled = 2`) on cgroup v2 (`systemd` cgroup driver).
2. On `2026-12-16 23:23 CST`, `apt-get upgrade` upgraded `nvidia-container-toolkit` / `libnvidia-container1` (`1.20.2-1 -> 1.20.3-1`), running alongside `docker.io 29.1.3`, `containerd 2.2.1`, `runc 1.3.4`, and kernel `6.8.0-155-generic`.
3. Passing legacy `--gpus=all` invokes `nvidia-container-cli` in **legacy prestart-hook mode**, which attempts to read back the container's existing cgroup v2 eBPF device-filter program and synthesize a combined BPF program. Under hardened BPF JIT (`net.core.bpf_jit_harden = 2`), the readback yields `0` valid instructions (`last insn is not an exit or jmp`), causing `runc` container init to abort with exit `125`.

---

## Why Native NVIDIA CDI (`--device=nvidia.com/gpu=all`) Beats Workarounds

| Approach | Keeps `bpf_jit_harden=2`? | Keeps cgroup v2 device isolation? | Requires Docker daemon restart? | Verdict |
|---|---|---|---|---|
| Lower `net.core.bpf_jit_harden` to `1` | No | Yes | No | Weakens host kernel BPF hardening |
| Set `no-cgroups = true` in `/etc/nvidia-container-runtime/config.toml` | Yes | **No** | Yes | Disables cgroup device filtering for NVIDIA containers |
| **Switch to native CDI (`--device=nvidia.com/gpu=all`)** | **Yes** | **Yes** | **No** | **Selected — cleanest & strongest** |

Docker `29.1.3` natively supports CDI (`docker info` already advertises `cdi: nvidia.com/gpu=all` from `/var/run/cdi/nvidia.yaml`), and `nvidia-cdi-refresh.service` + `nvidia-cdi-refresh.path` are already `enabled` to regenerate `/var/run/cdi/nvidia.yaml` automatically on boot (before container engines) and on any NVIDIA driver or toolkit upgrade.

![legacy vs CDI tradeoffs](../diagrams/22_addendum_nvidia_cdi_bpf_sandbox_fix/02_legacy_vs_cdi_tradeoffs.svg)

---

## Config Diff (`~/.hermes/config.yaml`)

See also [config-snippet.yaml](config-snippet.yaml).

```diff
   docker_extra_args:
     - --add-host=host.docker.internal:host-gateway
-    - --gpus=all
-    - --device=/dev/nvidia0
-    - --device=/dev/nvidia1
-    - --device=/dev/nvidiactl
-    - --device=/dev/nvidia-uvm
-    - --device=/dev/nvidia-uvm-tools
+    - --device=nvidia.com/gpu=all
     - --cap-add=NET_RAW
     - --security-opt=no-new-privileges=false
     - --pids-limit=512
     - --security-opt=seccomp=/home/smduck/Documents/hermes-sessions/sandbox/seccomp-hermes-net.json
     - --network=hermes-sbx
```

---

## Live Verification

![CDI lifecycle and verification](../diagrams/22_addendum_nvidia_cdi_bpf_sandbox_fix/03_cdi_lifecycle_and_verification.svg)

1. **Direct `docker run` with exact Hermes flags + `--device=nvidia.com/gpu=all`:**
   ```text
   GPU 0: NVIDIA GeForce RTX 4080 SUPER (UUID: GPU-6c95bc33-04a8-ce14-7f08-13bec72e933c)
   GPU 1: NVIDIA GeForce RTX 5070 (UUID: GPU-303fbf50-405e-57ee-055a-a2da8ee537bd)
   EXIT_FULL_CDI=0
   ```
2. **End-to-end Hermes `tools.terminal_tool` sandbox execution (`task_id="cdi-verify-test"`):**
   ```text
   exit_code: 0
   error: None
   uid=1000(pn) gid=1000(pn) groups=1000(pn)
   GPU 0: NVIDIA GeForce RTX 4080 SUPER (UUID: GPU-6c95bc33-04a8-ce14-7f08-13bec72e933c)
   GPU 1: NVIDIA GeForce RTX 5070 (UUID: GPU-303fbf50-405e-57ee-055a-a2da8ee537bd)
   -rw-r--r-- 1 pn pn 0 Dec 17 09:17 /workspace/.cdi_probe
   SANDBOX_OK
   ```
3. **CDI boot & upgrade persistence verified:**
   - `nvidia-cdi-refresh.service`: `enabled` (drop-in `10-container-engines.conf`, exited `0/SUCCESS`, generated CDI spec `v0.7.0` at `/var/run/cdi/nvidia.yaml`)
   - `nvidia-cdi-refresh.path`: `enabled`, `active (waiting)`
4. **Host security & running workloads untouched:**
   - `net.core.bpf_jit_harden = 2` unchanged
   - Zero Docker daemon restarts; all 6 active containers (`open-webui`, `searxng`, `chromadb`, `odysseus`, `ntfy`, `openclaw`) stayed running uninterrupted.

---

## Rollback

```bash
cp -p /home/smduck/.hermes/config.yaml.bak-1797498982 /home/smduck/.hermes/config.yaml
```
