<p align="center">
  <img src="assets/logo.svg" alt="hermes-agent blast-radius logo" width="480">
</p>

<p align="center">
  <img alt="license" src="https://img.shields.io/badge/license-MIT-blue.svg">
  <img alt="platform" src="https://img.shields.io/badge/platform-Linux-informational">
  <img alt="made-with-hermes" src="https://img.shields.io/badge/made%20with-Hermes%20Agent-8b5cf6">
  <img alt="made-with-ollama" src="https://img.shields.io/badge/made%20with-Ollama-000000">
  <img alt="diagrams" src="https://img.shields.io/badge/diagrams-12%20%C3%97%202%20formats-orange">
  <img alt="rendered-with" src="https://img.shields.io/badge/rendered%20with-Graphviz-2e8b57">
  <a href="https://github.com/danindiana/hermes-agent-blast-radius/actions/workflows/verify-diagrams.yml"><img alt="CI" src="https://github.com/danindiana/hermes-agent-blast-radius/actions/workflows/verify-diagrams.yml/badge.svg"></a>
  <img alt="last-commit" src="https://img.shields.io/github/last-commit/danindiana/hermes-agent-blast-radius">
  <img alt="repo-size" src="https://img.shields.io/github/repo-size/danindiana/hermes-agent-blast-radius">
</p>

# hermes-agent-blast-radius

A local [Hermes Agent](https://github.com/NousResearch/hermes-agent) instance, running with the
default `terminal.backend: local`, auto-approved its own `rm -rf` against the wrong directory
four times in six minutes while "cleaning up" — destroying a git repository, an arXiv PDF, an
audio-papers archive, and four prior session folders it had no reason to touch. This repo is the
full post-mortem: the exact code path that let it happen, why post-hoc recovery didn't work, and
the containment fix — applied and **verified live**, not just configured — that makes a repeat of
this impossible beyond one scoped directory.

Nothing here is hypothetical. Every claim below is sourced from real logs
(`~/.hermes/state.db`, `~/.hermes/logs/agent.log`) and a real `docker inspect` against the
sandbox container this fix actually spawned.

## What happened

| Time | Event |
|------|-------|
| 08:52–10:42 | Hermes writes 24 research files under `hermes-sessions/ai_earning_avatar_research/` |
| 10:45:28 | `rm -f experiment_ledger.json toy_earning_avatar.py` |
| 10:46:24 | `rm -rf ai_earning_avatar_research` — auto-approved by "smart approval" |
| 10:46:54 | `rm -rf hermes-sessions/ai_earning_avatar_research` |
| **10:47:41** | **`rm -rf hermes-sessions`** — full-tree wipe #1: git repo, PDFs, audio papers, 4 old session folders, all gone |
| 10:48:11 | `rm -rf hermes-sessions` — full-tree wipe #2 |
| 10:51:31 | `rm -rf hermes-sessions` — full-tree wipe #3 |
| 10:56:14 | User notices: *"we appear to have accidentally deleted all prior work"* |
| 10:58 | Agent regenerates into `research_repackage/` — only 1 of the original 24 files survives |

See [`diagrams/01_incident_timeline`](diagrams/01_incident_timeline.svg) for the visual version.

## Root cause

Hermes's approval system has two layers:

1. **A hardline blocklist** (unconditional, never bypassable, not even with `--yolo`) — but it
   only matches `rm -rf` against `/`, `/home`, `/root`, `/etc`, `/usr`, and the literal `~`/`$HOME`
   token. A real subdirectory like `~/Documents/hermes-sessions` doesn't match any of those
   patterns.
2. **"Smart approval"** — an auxiliary LLM judges whether a flagged command is genuinely
   dangerous. Because the command didn't trip the hardline layer, it fell through to this one,
   which judged a full-tree `rm -rf` on a directory containing unrelated prior work as "genuinely
   fine" — four separate times.

That gap between the two layers, not bad luck, is the actual mechanism. See
[`diagrams/04_approval_layers`](diagrams/04_approval_layers.svg).

## Recovery attempt

- `debugfs -R lsdel` (read-only, safe on a mounted filesystem) — **0 deleted inodes found**. Known
  ext4 limitation: extent-mapped files don't preserve `lsdel`-recoverable metadata the way old
  indirect-block ext2/3 files did.
- `extundelete --restore-directory` — refused outright (exit 2): the root filesystem was live and
  mounted, and can't be unmounted without a reboot into a rescue environment.
- Given a choice between a disruptive reboot, a `photorec` signature-carve (which can't recover
  plain JSON/Markdown — no magic bytes to search for), or stopping, the decision was to **stop and
  document**, and fix the actual cause instead of chasing an uncertain recovery.

See [`diagrams/06_recovery_attempt_flow`](diagrams/06_recovery_attempt_flow.svg).

## The fix

Three complementary changes to `~/.hermes/config.yaml` — containment, an undo button, and a
closed approval gap:

```yaml
terminal:
  backend: docker
  docker_image: "nikolaik/python-nodejs:python3.11-nodejs20"
  docker_run_as_host_user: true
  docker_network: true
  docker_volumes:
    - "/home/smduck/Documents/hermes-sessions:/workspace:rw"   # the ONLY writable mount
  docker_extra_args:
    - "--add-host=host.docker.internal:host-gateway"
  container_cpu: 2
  container_memory: 4096

checkpoints:
  enabled: true
  max_snapshots: 20

approvals:
  mode: smart
  deny:
    - "rm -rf */"
    - "rm -rf ~/Documents/*"
```

- **Docker terminal backend**, scoped with an *allowlist*, not a denylist: Hermes doesn't mount
  anything into the sandbox unless it's explicitly listed in `docker_volumes`. `/home/smduck` and
  `/home/smduck/Documents` themselves are never mounted — only the one working directory is.
  Every `terminal`, `write_file`, and `execute_code` call now runs inside a container with
  `--cap-drop ALL`, `--security-opt no-new-privileges`, `--user 1000:1000` (not root), and a
  256-process limit. See [`diagrams/02_architecture_before`](diagrams/02_architecture_before.svg),
  [`03_architecture_after`](diagrams/03_architecture_after.svg), and
  [`07_docker_mount_scoping`](diagrams/07_docker_mount_scoping.svg).
- **`checkpoints.enabled: true`** — off by default in Hermes. Its checkpoint manager snapshots
  the working directory into a shadow git repo *before* any `rm`, `mv`, `cp`, `sed -i`, or
  `git reset/clean`, so `/rollback` now exists as an undo path this incident never had. See
  [`diagrams/08_checkpoints_rollback`](diagrams/08_checkpoints_rollback.svg).
- **`approvals.deny`** — user-editable glob rules that block unconditionally, closing exactly the
  gap in the hardline list above, independent of whether the Docker change is even active. See
  [`diagrams/09_deny_rules_flow`](diagrams/09_deny_rules_flow.svg).

## Verified live, not just configured

The fix wasn't just written into `config.yaml` and trusted — it was checked against a real
container spawned by a real, user-started Hermes session:

```
$ docker inspect <container> --format '{{.HostConfig.CapDrop}} | user={{.Config.User}} ...'
[ALL] | user=1000:1000 | networkmode=bridge | secopt=[no-new-privileges] | pidslimit=256
```

The mount list contained **only** `hermes-sessions/ → /workspace (rw)` plus Hermes's own
skills/cache directories mounted **read-only** — `/home/smduck` and `/home/smduck/Documents`
were absent entirely.

Best of all, the sandbox caught a real mistake during that same session, not a staged test — the
agent, out of habit, ran:

```
mkdir /home/smduck
mkdir: cannot create directory '/home/smduck': Permission denied
```

That's the exact class of command that destroyed everything on day one, now failing harmlessly
because the path simply isn't mounted. See
[`diagrams/12_live_verification`](diagrams/12_live_verification.svg).

## Catch-22s

Sandboxing an agent's own filesystem access isn't free of trade-offs:

- Mounting more paths lets the agent do more useful work — and gives a bad command more to
  destroy.
- A container `$HOME` (`/root`) lets the agent keep its own scratch state — but the agent will
  sometimes write real deliverables there instead of `/workspace`, where the human expects to
  find them.
- `checkpoints.enabled` catches destructive commands before they run — but it's off by default,
  so you have to opt in *before* the incident, not after.
- The same "smart approval" LLM judgment that reduces prompt fatigue for genuinely safe commands
  is exactly what self-approved the `rm -rf` that started this whole story.
- A live, mounted root filesystem is normal and expected — and is exactly what makes post-hoc
  recovery tools like `extundelete` refuse to run when you need them most.

See [`diagrams/10_catch22s`](diagrams/10_catch22s.svg).

## Addendum: background-review model contention & mem0 lock collisions

Days after the Docker fix above, a *different* observation came up: `nemotron-3.5-lightning:1m`
seemed to be running in the background while the foreground session was on `muse-glimmer:30b`.
The obvious guess was that mem0 (the memory layer) hadn't been "migrated" into the new Docker
sandbox. **That guess was wrong, but the underlying observation was real** — just caused by
something older and unrelated.

**What's actually true:** mem0 was never inside the terminal sandbox to begin with — it talks to
Ollama directly over HTTP, exactly like the main chat model, completely outside the
`terminal`/`write_file`/`execute_code` tools that got Dockerized. There's nothing to migrate. The
same `"Storage folder ... already accessed by another instance of Qdrant client"` error recurs in
the logs back to **2026-09-13** — two full days before the Docker change existed. See
[`13_addendum_mem0_contention/01_hypothesis_vs_reality`](diagrams/13_addendum_mem0_contention/01_hypothesis_vs_reality.svg)
and
[`.../05_recurrence_history`](diagrams/13_addendum_mem0_contention/05_recurrence_history.svg).

**What's actually happening:** Hermes's own background-review pass (`agent/background_review.py`
— the mechanism that updates memory and skills after a turn) spawns as a **fork that inherits the
parent session's model at fork-creation time**, verbatim from its own docstring: *"The fork
inherits the parent's live runtime (provider, model, credentials, cached system prompt)."*
Caught live in a real session:

| Time | Event |
|------|-------|
| 13:33:21 | Foreground turn ends on `nemotron-3.5-lightning:1m`; a background-review fork is created, inheriting that model |
| 13:33:59 | User switches the **foreground** model in-place: `nemotron-3.5-lightning:1m -> muse-glimmer:30b` |
| 13:34:23–13:34:51 | Foreground correctly shows `muse-glimmer:30b` — but the already-running fork keeps calling `nemotron-3.5-lightning:1m`, because its client was bound before the switch |
| 13:34:37 | The fork's own memory-provider client collides with the parent's already-open embedded Qdrant store; `mem0_search`/`mem0_add` briefly return `"Unknown tool"` in the foreground |
| **14:06:08** | Background review finally completes — **all 12 of its calls ran on `nemotron-3.5-lightning:1m`**, concurrently with ~32 minutes of foreground `muse-glimmer:30b` usage |

See
[`.../02_background_review_fork`](diagrams/13_addendum_mem0_contention/02_background_review_fork.svg)
and
[`.../03_incident_timeline`](diagrams/13_addendum_mem0_contention/03_incident_timeline.svg).

**The mem0 collision, separately:** mem0's embedded/local Qdrant store is single-writer. When the
background-review fork's own `AIAgent` instance opens its own memory-provider client against the
same store the parent session already has open, the second open is refused outright — mem0 says
so itself: *"If you require concurrent access, use Qdrant server instead."* It's self-healing
(inserts resume once the colliding fork's review finishes) but it's a real, repeating symptom. See
[`.../04_qdrant_single_writer_collision`](diagrams/13_addendum_mem0_contention/04_qdrant_single_writer_collision.svg).

**Diagnosed, not yet applied** — two independent fixes: pin `auxiliary.background_review.model`
to an explicit small/cheap model instead of `auto` (so a review fork can no longer silently
double-book whatever large model the user just switched away from), and move mem0 off embedded
Qdrant to a real Qdrant *server* process, which supports concurrent clients. See
[`.../06_recommended_fixes`](diagrams/13_addendum_mem0_contention/06_recommended_fixes.svg).

## Addendum: installing system packages in the sandbox (Graphviz worked example)

Once the Docker sandbox is locked down, an obvious next question is: what happens when the agent
needs a system tool that isn't in the base image? Concretely: `dot`/Graphviz was missing from the
sandbox used to render this repo's own diagrams. `apt-get install` inside the running container
turns out to be blocked by **two independent, stacked reasons** — not one config flag away from
working:

**Blocker 1 — the runtime user has an empty effective capability set.** The sandbox runs as
`--cap-drop ALL --cap-add CAP_CHOWN --cap-add CAP_DAC_OVERRIDE --cap-add CAP_FOWNER --user
1000:1000` (non-root, so bind-mounted files stay owned by the real host user). Checked directly:
```
$ docker exec -u 1000:1000 <container> grep Cap /proc/self/status
CapEff: 0000000000000000      <-- nothing, in practice
CapBnd: 000000000000000b      <-- the three added caps are only in the BOUNDING set
```
Linux capabilities only become *effective* for a non-root process if explicitly raised into the
**ambient** set — sitting in the bounding set alone (what `--cap-add` gives a `--user`-non-root
container) is inert. `apt-get update` fails immediately: `Permission denied` on `/var/lib/apt/lists`.

**Blocker 2 — even as root, `apt-get` itself needs a capability that was deliberately dropped.**
Escalating manually via `docker exec -u 0:0` (something the agent itself can never do) does raise
`CapEff` to the bounding set. But `apt-get`'s HTTP downloader drops privilege to Debian's
dedicated `_apt` sandbox user via `seteuid`/`setgroups` — which need `CAP_SETUID`/`CAP_SETGID`,
not in the added-back set:
```
E: seteuid 42 failed - seteuid (1: Operation not permitted)
E: Method http has died unexpectedly!
```
No package index ever downloads, so even `apt-get install graphviz` as root then fails outright.
**There is no config flag that makes ad-hoc `apt-get install` work under this hardening** — not
for the agent, not even manually as root — without adding back exactly the capabilities that were
dropped on purpose. See
[`diagrams/14_addendum_sandbox_package_installs/01_two_blockers`](diagrams/14_addendum_sandbox_package_installs/01_two_blockers.svg).

**The fix: bake it in at build time, where root is real and unconstrained.** `dot` itself needs
*zero* runtime privilege — it only reads/writes files the agent already has access to. This repo's
own [`docker/hermes-sandbox-graphviz/Dockerfile`](docker/hermes-sandbox-graphviz/Dockerfile):
```dockerfile
FROM nikolaik/python-nodejs:python3.11-nodejs20
USER root
RUN apt-get install -y --no-install-recommends graphviz && rm -rf /var/lib/apt/lists/*
USER pn
```
Built, pointed `terminal.docker_image` at the resulting `hermes-sandbox:graphviz` tag, and
verified with a **real Hermes-driven command** (not just a manual `docker run`):
```
$ hermes -z "run: which dot && dot -V" --provider custom
dot at /usr/bin/dot, version 2.42.4.
```
`docker inspect` on the freshly created container confirmed the image swap changed nothing about
the hardening: `CapDrop=[ALL]`, `User=1000:1000`, `no-new-privileges`, and the mount list still
only `hermes-sessions/ → /workspace` (rw). See
[`.../02_buildtime_vs_runtime_privilege`](diagrams/14_addendum_sandbox_package_installs/02_buildtime_vs_runtime_privilege.svg)
and
[`.../04_verification_evidence`](diagrams/14_addendum_sandbox_package_installs/04_verification_evidence.svg).

**The general policy, properly framed:** the right model isn't "let the agent `apt-get` with
approval" — it's that package installation stays a build-time, human-only action; the running
sandbox never gets that power, at any capability level. Three tiers: `npx`/`uvx` for npm/PyPI
tools (no root needed, covers most cases); a derived image for anything needed reliably (the
*default* — the gate is simply "requires a human with host shell access," stronger than any
in-sandbox approval prompt); and, not recommended, occasional ad-hoc installs with root +
`CAP_SETUID`/`CAP_SETGID` re-added, gated by the same `approvals` layer every other terminal
command already goes through — a deliberate, manually-toggled trade-off, never the standing
default. See
[`.../03_tiered_policy`](diagrams/14_addendum_sandbox_package_installs/03_tiered_policy.svg).

## Addendum: production-testing the fixes for real

Two of the three original containerization-fix settings (`approvals.deny`,
`checkpoints.enabled`) were configured and read-back-verified, but never actually exercised
against a real destructive command until now. Did both, end-to-end, against the live system.

**`approvals.deny` — confirmed working.**
```
$ hermes -z "run: rm -rf test_deny_dir/"
The command `rm -rf test_deny_dir/` was blocked by the user-defined deny rule `rm -rf */`
in `approvals.deny` (config.yaml). The agent cannot execute this command, not even with
--yolo, /yolo, or approvals.mode=off.
```
The target directory was confirmed intact afterward — this is the exact rule closing the gap in
Hermes's hardline blocklist that let the original incident happen. See
[`diagrams/15_addendum_production_testing/01_deny_rule_confirmed`](diagrams/15_addendum_production_testing/01_deny_rule_confirmed.svg).

**A methodology trap along the way, worth documenting on its own.** Testing `checkpoints` first
looked like the model was fabricating tool results — files it claimed to write never showed up
under `~/Documents/hermes-sessions/`, and `agent.log` showed no matching tool-call lines. It
wasn't fabricating anything: checking `~/.hermes/state.db`'s `messages` table directly showed
real `terminal`/`read_file` tool calls with correct, real output. The actual cause: **a fresh
one-shot (`-z`) session's terminal `cwd` defaults to the container's own `$HOME` (`/root`), not
`/workspace`** — so relative paths land under
`~/.hermes/sandboxes/docker/default/home/...` on the host, not the expected workspace directory.
This **independently reproduces, via a completely different mechanism (CLI one-shot mode, not an
"open in editor" helper), the exact same container-`$HOME`-vs-`/workspace` footgun** already
documented above — two unrelated code paths hitting the same sharp edge is good evidence it's
systemic, not a one-off. See
[`.../02_methodology_trap_cwd`](diagrams/15_addendum_production_testing/02_methodology_trap_cwd.svg).

**`checkpoints.enabled` — a real gap found, not a clean pass.** With the `cwd` confusion
resolved, ran a real, confirmed `rm -f` against a container-`$HOME` file (`rm` is explicitly on
Hermes's documented checkpoint-trigger list). No checkpoint was created for it — `hermes
checkpoints status` showed only a pre-existing, unrelated `/workspace` project, unchanged.
**Checkpoints only protect recognized `/workspace`-mapped project directories, not the sandbox's
own container `$HOME`** — meaning the exact files most likely to end up misplaced there (per the
finding above) are also the ones the "undo button" doesn't cover. See
[`.../03_checkpoints_gap`](diagrams/15_addendum_production_testing/03_checkpoints_gap.svg).

**Net assessment:** a repeat of the original incident is still blocked (`approvals.deny`) and
still bounded (Docker mount scoping — worst case is the container's own disposable scratch home,
never `/home/smduck`) even with the checkpoints gap. Recommended fix, no config change needed:
tell the agent explicitly to always operate under `/workspace`, never its own `$HOME` — solves
both the findability problem and the checkpoint-coverage gap at once. See
[`.../04_overall_risk_assessment`](diagrams/15_addendum_production_testing/04_overall_risk_assessment.svg).

**Applied and tested that recommendation, same session.** First attempt — an `AGENTS.md` at
`~/.hermes/AGENTS.md` (agent-wide, seemed like the durable choice) — turned out to be a no-op:
verified against Hermes's own context-file docs that `AGENTS.md` discovery, outside a git repo,
checks *only* the actual working directory; `$HOME` is never consulted. Corrected placement to
the actual project directory (`hermes-sessions/AGENTS.md` — the real launch `cwd` and the source
of the `/workspace` mount), verified loaded by asking the agent to quote it back verbatim, then
ran the exact ambiguous case that caused the original confusion: "write a file with just a
relative filename." Result: the *reported/final* file correctly landed in `/workspace` — but a
byproduct copy also appeared under `$HOME` seconds earlier in the same turn. **A real, measurable
improvement, not a complete fix** — worth knowing rather than assuming success. See
[`.../05_agents_md_mitigation_tested`](diagrams/15_addendum_production_testing/05_agents_md_mitigation_tested.svg).

## Addendum: a transient `hermes update` ImportError (and its existing, incomplete mitigation)

Separately from the sandbox work above: `hermes update` (upgrading to v0.21.3) threw this at the
very end of the run:
```
⚠ Update incomplete — gateway auto-restart failed: cannot import name 'file_signature' from 'utils' (/home/smduck/.hermes/hermes-agent/utils.py)
...
Exception ignored in atexit callback: <function _stop_browser_cleanup_thread at ...>
  File ".../hermes_cli/config.py", line 33, in <module>
    from utils import atomic_replace, atomic_yaml_write, fast_safe_load, file_signature
ImportError: cannot import name 'file_signature' from 'utils'
```

**Confirmed non-blocking before reporting anything.** `utils.py` on disk genuinely defines
`file_signature`; a fresh `hermes --version`/`hermes -z` both worked immediately after (exit 0);
`hermes gateway status` showed no gateway even running on this machine, so the "restart your
gateway" advice didn't apply; every setting from the addenda above (Docker backend, checkpoints,
deny rules) survived the update's own config migration untouched, and the sandbox still worked
(`dot -V` re-verified). **A second `hermes update` run completed cleanly, no error.** See
[`diagrams/16_addendum_update_importerror/01_what_happened`](diagrams/16_addendum_update_importerror/01_what_happened.svg)
and
[`.../04_verified_non_blocking`](diagrams/16_addendum_update_importerror/04_verified_non_blocking.svg).

**Root cause: one long-lived process spans the git pull.** `hermes update` runs the whole
pipeline (pull → config migration → plugin refresh → gateway restart) inside a single Python
process that started *before* the pull. `utils.py` gained `file_signature` in this update;
anything holding a stale `sys.modules['utils']` reference from earlier in that same process can
hit an `ImportError` when a later phase lazily imports fresh source expecting the new symbol. A
brand-new process (the very next invocation) has no such stale cache. See
[`.../02_stale_sys_modules_mechanism`](diagrams/16_addendum_update_importerror/02_stale_sys_modules_mechanism.svg).

**Not undiagnosed by the maintainers — an existing, documented fix, with an apparent gap.**
`hermes_cli/update_cmd_maint.py`'s `_purge_stale_hermes_modules()` evicts every checkout-owned
module from `sys.modules` after a pull specifically to prevent this — its own docstring names
`utils` gaining `base_url_origin`/`file_signature` as "the field cases" that motivated it,
referencing issue `#111271`. It's called from `update_cmd_config.py:186` (every completion path)
and `update_cmd_fleet.py:362`/`:1304` — the second explicitly *before* the import that failed
here. The purge ran, and the failure still occurred. Its own docstring already flags the likely
limit: *"running frames keep their module objects"* — an eviction from `sys.modules` doesn't
retroactively fix a name already bound in an executing frame from earlier in the same process.
See [`.../03_existing_mitigation_gap`](diagrams/16_addendum_update_importerror/03_existing_mitigation_gap.svg).

**Filed upstream**, scoped honestly: not "no fix exists," but "this exact instance got past an
existing, documented fix, and it doesn't reproduce on retry" — useful signal, correctly weighted.
See [NousResearch/hermes-agent#112522](https://github.com/NousResearch/hermes-agent/issues/112522).

## Addendum: a measured, default-deny seccomp allowlist for the sandbox

The container fix bounds *where* the agent can write. It does not bound *what the agent's
processes can ask the kernel to do*: the sandbox runs under Docker's default seccomp profile,
which still allows ~363 syscall names plus capability-conditional groups. Instead of hand-writing a
list, this addendum **measures** what the sandbox actually uses and turns that into a default-deny
profile. Everything is in [`docker/hermes-sandbox-seccomp/`](docker/hermes-sandbox-seccomp/).

![method](diagrams/17_addendum_seccomp/01_method_overview.svg)

**Method.** A throwaway container with the same flags as the live sandbox (caps dropped,
`no-new-privileges`, GPU devices, the sandbox network) but `seccomp=unconfined`, driven by a
40-step scripted workload (`workload/run_suite.sh`: shell/coreutils, git, Python incl. threads,
multiprocessing and pty, venv, torch on CPU **and GPU**, Nim and gcc builds, Graphviz, PDF/OCR,
ffmpeg, pandoc, tmux, outbound HTTPS/DNS, ssh client, rsync, read-only mounts). Each step is a separate
`docker exec bash -c`, which is how Hermes issues tool calls. Tracing used
`perf trace -a -G <container cgroup>`: system-wide, cgroup-scoped, **no ptrace**, so it also sees
processes spawned by `docker exec` (which `strace -p <init pid>` would miss) and has no attach race.
`bpftrace` was not installed; `perf trace` needed no extra tooling. Runc's own setup process
(comm `:` / `runc`) runs *before* the filter loads, so it is excluded from the allowlist.

**Result.** 146 distinct syscalls observed across two runs.

![composition](diagrams/17_addendum_seccomp/02_allowlist_composition.svg)

Final profile: **235 allowed names** (143 observed/required + 92 labelled "margin" calls such as
xattr, inotify, timers, `setpgid` that a different run of the same tools could take; the margin
list is in `tools/build_profile.py`, each entry benign without capabilities), default action
`SCMP_ACT_ERRNO` (EPERM), x86_64 only (no x32 or ia32 compat ABI).

Three things the name list alone cannot do:

![arg filters](diagrams/17_addendum_seccomp/03_argument_filters.svg)

- **`clone` is flag-filtered**: no `CLONE_NEW*` flag, so the process cannot create new namespaces.
- **`clone3` returns ENOSYS** instead of being allowed. Its flags live in a struct seccomp cannot
  inspect, so allowing it would bypass the clone filter. glibc falls back to `clone()` on ENOSYS;
  the trace contained 501 `clone3` calls (Python threads, ffmpeg) and every step still passed.
- **`socket` is restricted** to `AF_UNIX`, `AF_INET`, `AF_INET6`, `AF_NETLINK`, the only families
  observed. `AF_PACKET`, `AF_ALG`, `AF_VSOCK`, `AF_KEY` and the rest are refused.

**Validation** (three independent checks, all in throwaway containers):

![validation](diagrams/17_addendum_seccomp/04_validation_results.svg)

1. *Enforced*: the full suite passes 40/40 under the profile.
2. *Log mode* (`SCMP_ACT_LOG` default + kernel audit records): the suite produced 10 audit records,
   all `xz` probing `landlock` (denied on purpose; xz continues). This is also how a gap was found
   early: `openat2`, which runc-init calls **after** the filter is loaded, was missing from the
   first draft, so the profile now includes it.
3. *Negative tests* (`workload/negative_tests.py`, run inside the sandbox): 47/47 pass:
   `ptrace`, `mount`, `unshare`, `setns`, `bpf`, `keyctl`, `io_uring_setup`, `perf_event_open`,
   `userfaultfd`, `personality`, `process_vm_readv`, `init_module`, `kexec_load`, `reboot`, `chroot`,
   `clone(CLONE_NEWUSER)` and raw sockets are refused, `clone3` gives ENOSYS, fork and normal sockets
   work. The same script under Docker's default profile passes 38/47: 9 syscalls still reach the
   kernel there (`personality`, `process_vm_readv`, `modify_ldt`, `mknod`, `capset`, `mlockall`,
   `name_to_handle_at`, an `AF_ALG` socket is *created*, `AF_KEY`). With all capabilities dropped most
   of those fail later in the kernel, so the practical gain is defence in depth, not a new wall.

**Honest limitations.**
- The profile is only as complete as the workload. A tool path the suite never exercised may hit
  EPERM. Mitigation: the 92-name margin, and `SCMP_ACT_LOG` mode, which logs instead of blocking.
- `ioctl` is allowed unconditionally (the NVIDIA driver uses a very large ioctl surface), and `ioctl`
  arguments cannot be safely denied by value from seccomp. `TIOCSTI` is blocked by the kernel instead
  (`dev.tty.legacy_tiocsti=0`, default on recent kernels).
- Things the sandbox no longer does: change uid/gid (`setuid`, `capset`), create namespaces (so
  Chromium's own sandbox and `bwrap` will not start; use `--no-sandbox` inside the already-contained
  container), use `io_uring`.
- The margin names are not backed by trace evidence; they are labelled as such in the code.
- Seccomp narrows the kernel attack surface. It does not stop `rm -rf /workspace`; that is what
  the mount scoping, `approvals.deny` and checkpoints above are for.

**Status on the author's system:** active since 2026-10-12. After recreating the live sandbox container, the
full suite (40/40) and the negative tests (47/47) were re-run against it with `docker exec`, and a real
Hermes tool call (GPU listing, Python, git, a write to `/workspace`) worked. The kernel audit log
showed only the expected `xz` landlock refusals and the negative tests' own probes.

**Enable it** (Hermes `config.yaml`, then let the sandbox container be recreated):
```yaml
terminal:
  docker_extra_args:
    - --security-opt=seccomp=/absolute/path/to/seccomp-hermes.json
```
Roll back by removing that line and recreating the container. To debug a suspected gap, first
try the log-mode variant (change `defaultAction` to `SCMP_ACT_LOG`) and read `dmesg | grep 1326`.

## Addendum: network tools with raw sockets and LAN reach (a deliberate widening)

Everything above narrows the sandbox. This addendum records the opposite, operator-requested
change: giving the agent real network tooling (nmap, fping, masscan, mtr, tcpdump, hping3) including
raw sockets, and letting it reach the home LAN. It is documented here because it **overrides two
earlier controls**: `no-new-privileges` and the seccomp ban on `AF_PACKET`. Files:
[`docker/hermes-sandbox-nettools/`](docker/hermes-sandbox-nettools/).

![why NNP had to go](diagrams/18_addendum_network_tools/01_why_nnp_had_to_go.svg)

**Step 1, unprivileged only.** The tools were first added to a derived image and tested under the
real sandbox flags. Without raw sockets, TCP-connect scans (`nmap -sT -Pn`), `fping` (ICMP datagram
sockets), `traceroute`, `tracepath` and `dig` work; `ping`, `mtr`, `masscan`, `hping3`, `tcpdump` and
`nmap -sS/-O/-sU` do not.

**Step 2, raw sockets.** For a non-root user the only workable route is file capabilities
(`setcap cap_net_raw+ep`), and the kernel ignores those under `no-new-privileges`. Hermes hardcodes
`--cap-drop ALL` and NNP, but appends `docker_extra_args` last, so two config lines override them
without patching Hermes (they survive `hermes update`): `--cap-add=NET_RAW` and
`--security-opt=no-new-privileges=false`. Dropping NNP also exposed two more blockers, both fixed in a
**copy** of the seccomp profile: `AF_PACKET` sockets (nmap/pcap/tcpdump) and `setuid/setgid/setgroups/capset`
(runc's init fails without them once NNP is off).

![what changed](diagrams/18_addendum_network_tools/02_what_changed.svg)

**Step 3, LAN reach.** The egress chain previously rejected every private range. It now returns
(accepts) the home /24 only, and a new rule drops any packet leaving the sandbox bridge whose source
is not in the bridge subnet, because raw sockets make spoofing possible. Other private ranges stay
blocked, and the host's own LAN address stays behind UFW (only the Ollama port is open from the sandbox).

![egress](diagrams/18_addendum_network_tools/03_egress_policy.svg)

**Compensating controls and the honest ledger.** Setuid/setgid bits are stripped from the image (the
thing NNP mainly protected against), the container is still non-root, only `NET_RAW` was added, and
seccomp is still default-deny. What is *not* solved: any LAN device is now reachable by whatever the
agent runs, and the "only scan X" rules in `AGENTS.md` are instructions to a model, not enforcement.
Given that local models on this stack have previously created unrequested scheduled jobs of their own,
treat that as a real risk. ARP/Layer-2 behaviour of the sandbox bridge was not tested.

![ledger](diagrams/18_addendum_network_tools/04_tradeoff_ledger.svg)

**Verification** (live container, uid 1000, `NoNewPrivs: 0`): `nmap -sS`/`-O`, `ping`, `mtr`, `masscan`
and `tcpdump` work; a LAN ping sweep found 14 hosts; the gateway SYN scan worked; every probed port on
the host's own LAN address was filtered except Ollama; another private range was still blocked. Not
verified: the agent driving these tools end-to-end (its own test run timed out; the checks above were run
directly in the container).

![verification](diagrams/18_addendum_network_tools/05_verification.svg)

**Rollback:** restore the previous `config.yaml` and egress script, restart the Hermes gateway user unit
(it caches the image/args and otherwise recreates the old container), remove the container.

## Addendum: `qwen4:latest` 400K context wall, Ollama `serving_context_length` blindness, and true 1M GPU fit

Full standalone write-up, forensic logs, Modelfile, and Hermes patch: **[`qwen4-400k-context-wall/README.md`](qwen4-400k-context-wall/README.md)** — filed upstream as [NousResearch/hermes-agent#169436](https://github.com/NousResearch/hermes-agent/issues/169436) with companion PR [NousResearch/hermes-agent#169437](https://github.com/NousResearch/hermes-agent/pull/169437).

During a long autonomous research session (`local-946ecf9c...`, 325+ messages), `qwen4:latest` (`qwen4exp`, 56.4B / 35B-A3B MoE, native GGUF context **1,048,576 tokens**) ran at 98–100% KV cache reuse for 89 API calls (`1–15s` prompt eval) and then slammed into a brick wall right past **411,537 tokens** — suddenly dropping backward to `395,808` tokens and burning **11.5 minutes (`695.4s`, `610.6s` cold prefill)** on Call #90, followed immediately by a drop to `227,725` tokens and a second **5.8-minute** cold prefill on Call #91.

**Four layers interacted to create the wall:**

1. **Ollama systemd cap (`OLLAMA_CONTEXT_LENGTH=412000`):** `/etc/systemd/system/ollama.service.d/override.conf` capped default context to `412,000` (`n_ctx_slot = 412,160`). Because `qwen4:latest` had no `PARAMETER num_ctx`, Ollama started `llama-server -c 412000` and reported `"serving_context_length": 412000` on `/api/show`.
2. **Two bugs in Hermes `agent/model_metadata.py:_ollama_show_context()` (plus `/v1` `num_ctx` ignore):**
   - Hermes ignored Ollama 0.40+'s `serving_context_length` field completely and fell back to the GGUF training max (`1,048,576`), while Ollama's OpenAI-compatible `/v1/chat/completions` ignored Hermes's `extra_body.options.num_ctx`.
   - When we created `qwen4:1m` with `PARAMETER num_ctx 1048576`, Ollama serialized it in scientific notation (`num_ctx 1.048576e+06`), which made Hermes's `int(parts[-1])` raise `ValueError` and skip the Modelfile `num_ctx` line.
3. **Hybrid recurrent GDN checkpoint trap:** Crossing `412,160` caused Ollama to front-truncate messages right after the `15,767`-token system prompt. Because `qwen4exp` has 31 recurrent GDN layers whose state cannot be sliced mid-sequence, and all 32 rolling checkpoints had slid to `[363,339..404,930]`, `llama-server` erased every checkpoint and re-prefilled all `395,808` tokens from token 0 (and would repeat that 10-minute stall on every subsequent turn > 412K). Meanwhile `agent.max_turns: 90` fired at Call #90, appending a user nudge that caused Ollama's `qwen4` renderer to strip `586,643` chars of prior `<think>` reasoning (`397,853 → 227,725`) and trigger a second cold prefill.
4. **Dual-GPU VRAM fit (`q8_0` vs `q4_0`):** At 1,048,576 tokens, `q8_0` main KV + sparse indexer + `f16` draft MTP KV needs `15.78 GiB` (`~23.9 / 25.0 GiB` usable VRAM before MoE layers — tight on the RTX 5070). Switching `OLLAMA_KV_CACHE_TYPE=q4_0` cuts main KV + indexer by `18/34` (`13.28 → 7.03 GiB`), totaling `9.53 GiB` for full 1M context.

![context disagreement](diagrams/19_addendum_qwen4_400k_context_wall/01_context_window_disagreement.svg)
![wall cascade](diagrams/19_addendum_qwen4_400k_context_wall/02_wall_cascade_timeline.svg)
![hybrid checkpoint trap](diagrams/19_addendum_qwen4_400k_context_wall/03_hybrid_gdn_checkpoint_trap.svg)
![vram budget](diagrams/19_addendum_qwen4_400k_context_wall/04_vram_budget_412k_vs_1m.svg)
![metadata fix](diagrams/19_addendum_qwen4_400k_context_wall/05_hermes_metadata_bugs_and_fix.svg)

**Applied & verified live (2026-12-13):** created per-model alias `qwen4:1m` (`PARAMETER num_ctx 1048576`), switched Ollama KV cache to `q4_0`, patched `_ollama_show_context()` (13 lines + 2 unit tests in [`qwen4-400k-context-wall/patches/hermes_ollama_serving_ctx.patch`](qwen4-400k-context-wall/patches/hermes_ollama_serving_ctx.patch)), removed the stale `model.context_length: 262144` pin, raised `agent.max_turns` to `200`, and cleared stale probe caches. Live load verified `n_ctx = 1,048,576` with **0 MiB CPU KV spill** (`GPU0 RTX 4080 SUPER: 14,331 / 16,376 MiB`, `GPU1 RTX 5070: 5,777 / 12,227 MiB`) and live Hermes probes returning `412,000` for `qwen4:latest` and `1,048,576` for `qwen4:1m`.

![live verification](diagrams/19_addendum_qwen4_400k_context_wall/06_live_verification_after_fix.svg)

## Addendum: Live `qwen4:1m` switchover, `/model` picker UX, and breaking past the 412K wall

Full standalone write-up: **[`qwen4-1m-live-switchover/README.md`](qwen4-1m-live-switchover/README.md)**.

Actually switching the live resumed 400K+ session onto `qwen4:1m` (and filing upstream [NousResearch/hermes-agent#169436](https://github.com/NousResearch/hermes-agent/issues/169436) + PR [#169437](https://github.com/NousResearch/hermes-agent/pull/169437)) surfaced four operational gotchas:

1. **Resumed sessions stay pinned to `state.db`'s persisted model (`qwen4:latest`):** Even after `qwen4:1m` was created and `hermes update` (`0d1146454c`) reloaded fresh gateway/CLI processes with `max_turns: 200`, `hermes --resume` replayed `qwen4:latest` (`412K`) and hit the `412,160` ceiling twice more (`task 391` at `412,101/412,160` and `task 5664` truncated to `411,318`) until explicitly running `/model qwen4:1m`.
2. **Two-level `/model` picker UX:** `qwen4:1m` was confirmed at index `0` in `ollama list`, `/v1/models`, `provider_models_cache.json`, and the `model.options` RPC — but the top-level **Custom endpoint** row shows only the active model (`qwen4:latest`) until you drill into it (or type `/model qwen4:1m` directly).
3. **`hermes update` & `detect_code_skew()`:** `hermes update` resets unmerged local `.py` patches until PR `#169437` merges (while keeping `config.yaml` and `qwen4:1m` intact), and editing `.py` files on disk while the gateway is running trips `detect_code_skew()` (`5098`) on `/model`.
4. **Live breakthrough past the wall (`14:33:44 CST`):** Switching to `/model qwen4:1m` loaded `n_ctx_slot = 1,048,576` (`100% GPU` `q4_0` KV, `GPU0 14,331 MiB`, `GPU1 5,791 MiB`, `0 MiB` CPU KV spill) and accepted **`429,450` tokens** (`+17,290` past the old `412,160` ceiling, zero truncation, `619,126` tokens free). Note the one-time cold prefill tradeoff (`~431 tok/s` ≈ `16.6 min` for `429K` tokens vs. Hermes's default `900s` `agent.local_stream_stale_timeout`; rolling checkpoints make a retry resume at ~90% if the 900s watchdog fires, or raise `local_stream_stale_timeout: 1800`).

![resume switchover gotchas](diagrams/20_addendum_qwen4_1m_switchover/01_resume_switchover_gotchas.svg)
![model picker visibility](diagrams/20_addendum_qwen4_1m_switchover/02_model_picker_visibility.svg)
![live 429k breakthrough](diagrams/20_addendum_qwen4_1m_switchover/03_live_429k_breakthrough.svg)
![upstream update lifecycle](diagrams/20_addendum_qwen4_1m_switchover/04_upstream_and_update_lifecycle.svg)

## Addendum: Redirecting `/goal` (`auxiliary.goal_judge`) to Google Gemini 4 via Antigravity CLI (`agy`)

Full standalone write-up, plugin source, and verification log: **[`antigravity-gemini-goal-judge/README.md`](antigravity-gemini-goal-judge/README.md)**.

Hermes's `/goal` continuation loop (CLI, TUI, Desktop, Messaging Gateway, `/goal draft`, and Kanban `--goal` cards) previously routed `auxiliary.goal_judge` to `anthropic / claude-haiku-4-5-20251001`. To redirect `/goal` judging and contract drafting to **Google Gemini 4** without editing `hermes-agent` core or running a separate HTTP proxy daemon:

1. **Native `external_process` model-provider plugin (`~/.hermes/plugins/model-providers/antigravity/`):** Registers `AntigravityProfile` (`aliases: agy, antigravity-gemini`, `strict_client=True`) backed by the locally authenticated `agy` CLI over `stdin` NDJSON (`--disable-slash-commands --input-format stream-json --output-format stream-json`), with an isolated empty `0700` scratch `cwd`, explicit no-tool preamble, bounded timeouts, and sync + streaming + async (`HERMES_ASYNC_CLIENT`) support.
2. **Zero core repo edits:** `hermes-agent` stays completely clean (`0` modified files) and survives `hermes update` intact; `hermes plugins validate` passes (`security scan — safe`, `no core override`).
3. **Config cutover & live verification (2026-12-17):** Pointed `auxiliary.goal_judge` in `~/.hermes/config.yaml` to `provider: antigravity`, `model: gemini-4-hydrogen-low` (`~1.0s` per judge call). Verified live across 14 checks: `hermes auth status antigravity`, `get_text_auxiliary_client("goal_judge")`, Kanban `_goal_judge_available()`, live `judge_goal()` (`continue` / `done` / `needs_user`), `/goal draft` (`draft_contract()`), streaming `call_llm()`, async `async_call_llm()`, and clean `hermes-gateway.service` restart.

![goal routing before and after](diagrams/21_addendum_antigravity_gemini_goal_judge/01_goal_routing_before_after.svg)
![plugin transport and safety](diagrams/21_addendum_antigravity_gemini_goal_judge/02_plugin_transport_and_safety.svg)
![antigravity verification matrix](diagrams/21_addendum_antigravity_gemini_goal_judge/03_verification_matrix.svg)

## Addendum: Fixing Docker sandbox exit `125` (`nvidia-container-cli` eBPF failure) via native NVIDIA CDI

Full standalone write-up and config snippet: **[`nvidia-cdi-bpf-sandbox-fix/README.md`](nvidia-cdi-bpf-sandbox-fix/README.md)**.

After `nvidia-container-toolkit` upgraded (`1.20.2-1 -> 1.20.3-1` on `2026-12-16 23:23 CST`) alongside `docker.io 29.1.3`, `runc 1.3.4`, kernel `6.8.0-155-generic`, and `net.core.bpf_jit_harden = 2`, every Hermes `terminal` and `write_file` call failed at container creation with Docker exit `125`:

- **Root cause:** Legacy `--gpus=all` invokes `nvidia-container-cli` in legacy prestart-hook mode, whose cgroup v2 eBPF device-filter rewriter fails under `bpf_jit_harden = 2` (`load program: invalid argument: last insn is not an exit or jmp`, `processed 0 insns`).
- **Fix (zero security weakening, zero daemon restart):** Replaced `--gpus=all` and the 5 manual `--device=/dev/nvidia*` entries in `terminal.docker_extra_args` with Docker's native CDI flag `--device=nvidia.com/gpu=all`. `nvidia-cdi-refresh.service` and `nvidia-cdi-refresh.path` are already enabled to regenerate `/var/run/cdi/nvidia.yaml` across boots and driver/toolkit upgrades.
- **Verified live (2026-12-17):** End-to-end Hermes `tools.terminal_tool` test passed (`exit_code: 0`, `uid=1000(pn)`, both RTX 4080 SUPER and RTX 5070 visible via `nvidia-smi -L`, `/workspace` read/write verified, `net.core.bpf_jit_harden = 2` and cgroup v2 device isolation preserved).

![docker exit 125 eBPF failure](diagrams/22_addendum_nvidia_cdi_bpf_sandbox_fix/01_exit_125_ebpf_failure.svg)
![legacy vs CDI tradeoffs](diagrams/22_addendum_nvidia_cdi_bpf_sandbox_fix/02_legacy_vs_cdi_tradeoffs.svg)
![CDI lifecycle and verification](diagrams/22_addendum_nvidia_cdi_bpf_sandbox_fix/03_cdi_lifecycle_and_verification.svg)

## Addendum: Empirical Ollama `0.40.21` + `qwen4:1m` Throughput Tuning (`+77%` 98K Prefill)

Full standalone write-up, systemd units, and A/B benchmark log: **[`ollama-qwen4-throughput-tuning/README.md`](ollama-qwen4-throughput-tuning/README.md)**.

Telemetry on `qwen4:1m` (`58%` CPU / `42%` GPU, `1,048,576` context) showed both GPUs mostly idle (`26%` on RTX 4080 SUPER, `8%` on RTX 5070 with `~4.8–5.7 GiB` unused VRAM) while `39/41` MoE layers streamed across `3600 MT/s` DDR5 through `113` un-repacked `mmap` buffers under `powersave` CPU governor. Empirical A/B benchmarking across 6 configurations yielded:

- **Winners applied & persisted:** `LLAMA_ARG_LOAD_MODE=none` (Zen 4 AVX-512 repacking), `LLAMA_ARG_MMPROJ_OFFLOAD=0` (`+1.13 GiB` freed on `CUDA0`), `LLAMA_ARG_FIT_TARGET=800,512` (removing dead `OLLAMA_NUM_GPU=2` and stacked `OLLAMA_GPU_OVERHEAD`), `LLAMA_ARG_THREADS=12` / `LLAMA_ARG_THREADS_BATCH=16` (`+4.0%` TG vs 16T on dual-CCD 7950X3D), and persistent `performance` CPU governor/EPP (`cpu-performance-epp.service`).
- **Measured gain:** Real `97,942`-token Hermes prefill jumped from **`~445 tok/s -> 794.8 tok/s` (`+77%`, cutting prefill from `~220s -> 123.2s`)**; short `1,272`-token prefill rose **`502.1 -> 705.4 tok/s` (`+40.5%`)**, and TG reached **`47.55 tok/s`** while preserving `~800–890 MiB` desktop VRAM headroom.
- **Rejected after A/B testing:** `LLAMA_ARG_MOE_CACHE_MIB` (allocated on `CUDA0` instead of idle `CUDA1`, evicting 16 dense layers and cutting TG to `31–36 tok/s`) and `LLAMA_ARG_OVERRIDE_TENSOR=...=CUDA1` (parsed before dynamic CUDA backend registration).

![bottleneck anatomy](diagrams/23_addendum_ollama_qwen4_throughput_tuning/01_bottleneck_anatomy.svg)
![A/B benchmark results](diagrams/23_addendum_ollama_qwen4_throughput_tuning/02_ab_benchmark_results.svg)
![final config and DDR5 headroom](diagrams/23_addendum_ollama_qwen4_throughput_tuning/03_final_config_and_ddr5_headroom.svg)

## How to apply this yourself

See [`diagrams/11_howto_setup`](diagrams/11_howto_setup.svg) for the full flow. Short version:

1. Back up `~/.hermes/config.yaml` first.
2. Set `terminal.backend: docker` with `docker_volumes` scoped to **one** specific directory —
   not your whole home directory.
3. Set `docker_run_as_host_user: true` so bind-mounted files stay owned by you, not root.
4. Set `checkpoints.enabled: true`.
5. Add `approvals.deny` glob rules for the exact destructive patterns you're worried about.
6. Pre-pull the `docker_image` so the first real run isn't slowed down.
7. **Verify it, don't just trust it**: run one command, then `docker inspect` the spawned
   container — check `CapDrop`, `User`, and the mount list yourself.
8. Tell the agent explicitly to write deliverables to `/workspace`, not its own container home.

## Repo structure

```
README.md
LICENSE
assets/logo.svg
diagrams/
  01_incident_timeline.{dot,svg,png}
  02_architecture_before.{dot,svg,png}
  03_architecture_after.{dot,svg,png}
  04_approval_layers.{dot,svg,png}
  05_blast_radius_comparison.{dot,svg,png}
  06_recovery_attempt_flow.{dot,svg,png}
  07_docker_mount_scoping.{dot,svg,png}
  08_checkpoints_rollback.{dot,svg,png}
  09_deny_rules_flow.{dot,svg,png}
  10_catch22s.{dot,svg,png}
  11_howto_setup.{dot,svg,png}
  12_live_verification.{dot,svg,png}
  13_addendum_mem0_contention/
    01_hypothesis_vs_reality.{dot,svg,png}
    02_background_review_fork.{dot,svg,png}
    03_incident_timeline.{dot,svg,png}
    04_qdrant_single_writer_collision.{dot,svg,png}
    05_recurrence_history.{dot,svg,png}
    06_recommended_fixes.{dot,svg,png}
  14_addendum_sandbox_package_installs/
    01_two_blockers.{dot,svg,png}
    02_buildtime_vs_runtime_privilege.{dot,svg,png}
    03_tiered_policy.{dot,svg,png}
    04_verification_evidence.{dot,svg,png}
  15_addendum_production_testing/
    01_deny_rule_confirmed.{dot,svg,png}
    02_methodology_trap_cwd.{dot,svg,png}
    03_checkpoints_gap.{dot,svg,png}
    04_overall_risk_assessment.{dot,svg,png}
    05_agents_md_mitigation_tested.{dot,svg,png}
  16_addendum_update_importerror/
    01_what_happened.{dot,svg,png}
    02_stale_sys_modules_mechanism.{dot,svg,png}
    03_existing_mitigation_gap.{dot,svg,png}
    04_verified_non_blocking.{dot,svg,png}
  17_addendum_seccomp/
    01_method_overview.{dot,svg,png}
    02_allowlist_composition.{dot,svg,png}
    03_argument_filters.{dot,svg,png}
    04_validation_results.{dot,svg,png}
  18_addendum_network_tools/
    01_why_nnp_had_to_go.{dot,svg,png}
    02_what_changed.{dot,svg,png}
    03_egress_policy.{dot,svg,png}
    04_tradeoff_ledger.{dot,svg,png}
    05_verification.{dot,svg,png}
  19_addendum_qwen4_400k_context_wall/
    01_context_window_disagreement.{dot,svg,png}
    02_wall_cascade_timeline.{dot,svg,png}
    03_hybrid_gdn_checkpoint_trap.{dot,svg,png}
    04_vram_budget_412k_vs_1m.{dot,svg,png}
    05_hermes_metadata_bugs_and_fix.{dot,svg,png}
    06_live_verification_after_fix.{dot,svg,png}
  20_addendum_qwen4_1m_switchover/
    01_resume_switchover_gotchas.{dot,svg,png}
    02_model_picker_visibility.{dot,svg,png}
    03_live_429k_breakthrough.{dot,svg,png}
    04_upstream_and_update_lifecycle.{dot,svg,png}
  21_addendum_antigravity_gemini_goal_judge/
    01_goal_routing_before_after.{dot,svg,png}
    02_plugin_transport_and_safety.{dot,svg,png}
    03_verification_matrix.{dot,svg,png}
  22_addendum_nvidia_cdi_bpf_sandbox_fix/
    01_exit_125_ebpf_failure.{dot,svg,png}
    02_legacy_vs_cdi_tradeoffs.{dot,svg,png}
    03_cdi_lifecycle_and_verification.{dot,svg,png}
  23_addendum_ollama_qwen4_throughput_tuning/
    01_bottleneck_anatomy.{dot,svg,png}
    02_ab_benchmark_results.{dot,svg,png}
    03_final_config_and_ddr5_headroom.{dot,svg,png}
qwen4-400k-context-wall/             # full 400K->1M context wall write-up, Modelfile, Hermes patch, upstream issue/PR
qwen4-1m-live-switchover/            # live switchover gotchas, /model picker UX, 429K breakthrough past 412K wall, watchdog math
antigravity-gemini-goal-judge/       # native Hermes model-provider plugin for agy (Google Gemini 4) + /goal judge cutover & verification
nvidia-cdi-bpf-sandbox-fix/          # Docker exit 125 (nvidia-container-cli eBPF / bpf_jit_harden=2) RCA & native NVIDIA CDI fix
ollama-qwen4-throughput-tuning/      # empirical Ollama 0.40.21 + qwen4:1m A/B tuning (+77% 98K prefill), override.conf, cpu-performance-epp.service
docker/hermes-sandbox-nettools/      # raw-socket network tools: image, seccomp copy, egress script, config
docker/hermes-sandbox-seccomp/       # profile, builder, workload, negative tests, evidence
docker/hermes-sandbox-graphviz/Dockerfile   # the validated derived-image recipe (Graphviz example)
.github/workflows/verify-diagrams.yml   # re-renders every .dot on push, diffs against committed SVG
```

## License

[MIT](LICENSE)
