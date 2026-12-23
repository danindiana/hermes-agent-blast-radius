#!/usr/bin/env python3
"""Unit tests for seccomp profile tools and Antigravity Gemini goal-judge plugin client."""

from __future__ import annotations

import importlib.util
import json
import os
import stat
import sys
import tempfile
import textwrap
import time
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, str(path))
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _load_plugin_client(plugin_dir: Path):
    import types

    pkg_name = "agy_plugin_pkg"
    pkg = types.ModuleType(pkg_name)
    pkg.__path__ = [str(plugin_dir)]
    pkg.__package__ = pkg_name
    sys.modules[pkg_name] = pkg
    spec = importlib.util.spec_from_file_location(
        f"{pkg_name}.client", str(plugin_dir / "client.py")
    )
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


extract_syscalls = _load_module(
    "extract_syscalls", REPO_ROOT / "docker/hermes-sandbox-seccomp/tools/extract_syscalls.py"
)
build_profile_mod = _load_module(
    "build_profile", REPO_ROOT / "docker/hermes-sandbox-seccomp/tools/build_profile.py"
)
agy_client = _load_plugin_client(REPO_ROOT / "antigravity-gemini-goal-judge/plugin")


class SeccompToolTests(unittest.TestCase):
    def test_extract_syscalls_parses_normal_continued_and_filters_runc(self):
        sample = [
            "     0.000 ( 0.010 ms): python3/1234 openat(dfd: CWD, filename: \"/etc/hosts\") = 3\n",
            "     0.012 ( 0.005 ms): python3/1234 ... [continued]: read(fd: 3) = 42\n",
            "     0.020 ( 0.002 ms): runc:[2:INIT]/999 openat2(dfd: 1) = 4\n",
            "     0.025 ( 0.001 ms): :999/999 execve() = 0\n",
        ]
        res = extract_syscalls.parse_trace_lines(sample)
        self.assertEqual(set(res["syscalls"].keys()), {"openat", "read"})
        self.assertEqual(res["syscalls"]["openat"]["count"], 1)
        self.assertEqual(res["syscalls"]["read"]["count"], 1)
        self.assertEqual(res["runc_init_only"], {"openat2": 1, "execve": 1})

    def test_build_profile_matches_committed_seccomp_hermes_json(self):
        obs_path = REPO_ROOT / "docker/hermes-sandbox-seccomp/evidence/observed_syscalls.json"
        committed_path = REPO_ROOT / "docker/hermes-sandbox-seccomp/seccomp-hermes.json"
        with open(obs_path, encoding="utf-8") as fh:
            obs = {k: v["count"] for k, v in json.load(fh)["syscalls"].items()}
        with open(committed_path, encoding="utf-8") as fh:
            committed = json.load(fh)
        prof, rep = build_profile_mod.build_profile(obs)
        self.assertEqual(prof, committed)
        self.assertEqual(rep["allowlist_size"], 235)
        self.assertNotIn("clone3", prof["syscalls"][0]["names"])
        self.assertNotIn("pkey_alloc", prof["syscalls"][0]["names"])
        self.assertIn("openat2", prof["syscalls"][0]["names"])


class AntigravityClientTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old_home = os.environ.get("HERMES_HOME")
        os.environ["HERMES_HOME"] = self.tmp.name

    def tearDown(self):
        if self.old_home is None:
            os.environ.pop("HERMES_HOME", None)
        else:
            os.environ["HERMES_HOME"] = self.old_home
        self.tmp.cleanup()

    def _make_fake_agy(self, body: str) -> str:
        p = Path(self.tmp.name) / "fake_agy.py"
        p.write_text("#!/usr/bin/env python3\n" + textwrap.dedent(body), encoding="utf-8")
        p.chmod(p.stat().st_mode | stat.S_IXUSR)
        return str(p)

    def test_normalize_model_id_and_format_messages(self):
        self.assertEqual(agy_client.normalize_model_id("antigravity/gemini"), "gemini-4-hydrogen-low")
        self.assertEqual(agy_client.normalize_model_id("agy/neon"), "gemini-4-neon-high")
        self.assertEqual(agy_client.normalize_model_id(""), agy_client.DEFAULT_MODEL)
        prompt = agy_client.format_messages_for_agy([
            {"role": "system", "content": "Be brief."},
            {"role": "user", "content": [{"type": "text", "text": "Hello"}]},
        ])
        self.assertIn("[SYSTEM INSTRUCTIONS]\nBe brief.", prompt)
        self.assertIn("[USER]\nHello", prompt)

    def test_sync_completion(self):
        fake = self._make_fake_agy("""
            import json, sys
            _ = sys.stdin.readline()
            print(json.dumps({"event": "init", "conversation_id": "abc123"}), flush=True)
            print(json.dumps({"event": "result", "result": {"status": "OK", "response": "VERDICT: DONE", "usage": {"input_tokens": 10, "output_tokens": 3}}}), flush=True)
        """)
        client = agy_client.AntigravityClient(command=fake)
        resp = client.chat.completions.create(model="gemini", messages=[{"role": "user", "content": "check"}])
        self.assertEqual(resp.id, "agy-abc123")
        self.assertEqual(resp.choices[0].message.content, "VERDICT: DONE")
        self.assertEqual(resp.usage.total_tokens, 13)

    def test_streaming_large_stderr_does_not_deadlock(self):
        # Regression test: writing >128 KB to stderr while streaming stdout must never deadlock.
        fake = self._make_fake_agy("""
            import json, sys
            _ = sys.stdin.readline()
            sys.stderr.write("E" * 131072)
            sys.stderr.flush()
            print(json.dumps({"event": "init", "conversation_id": "bigerr"}), flush=True)
            print(json.dumps({"event": "step_update", "step_update": {"step_type": "agent_response", "text_delta": "hello "}}), flush=True)
            print(json.dumps({"event": "step_update", "step_update": {"step_type": "agent_response", "text_delta": "world"}}), flush=True)
            print(json.dumps({"event": "result", "result": {"status": "OK", "usage": {"input_tokens": 5, "output_tokens": 2}}}), flush=True)
        """)
        client = agy_client.AntigravityClient(command=fake)
        with client.chat.completions.create(
            model="gemini", messages=[{"role": "user", "content": "hi"}], stream=True, timeout=10
        ) as stream:
            chunks = [c.choices[0].delta.content for c in stream if c.choices[0].delta.content]
        self.assertEqual("".join(chunks), "hello world")

    def test_streaming_silent_hang_enforces_deadline(self):
        # Regression test: silent hang on stdout must raise TimeoutError when deadline expires.
        fake = self._make_fake_agy("""
            import sys, time
            _ = sys.stdin.readline()
            time.sleep(30)
        """)
        client = agy_client.AntigravityClient(command=fake)
        stream = client.chat.completions.create(
            model="gemini", messages=[{"role": "user", "content": "hang"}], stream=True, timeout=10
        )
        # Tighten deadline for fast test execution (0.6s instead of 25s)
        stream._deadline = time.monotonic() + 0.6
        t0 = time.monotonic()
        with self.assertRaises(TimeoutError):
            list(stream)
        elapsed = time.monotonic() - t0
        self.assertLess(elapsed, 4.0, f"Stream hung for {elapsed:.2f}s instead of timing out promptly")

    def test_streaming_multiline_burst_yields_immediately_without_selector_stall(self):
        # Regression test: multiple JSON lines written in a single OS pipe write followed by
        # a pause must all yield immediately (no TextIOWrapper + selectors 0.5s stall).
        fake = self._make_fake_agy("""
            import json, sys, time
            _ = sys.stdin.readline()
            burst = (
                json.dumps({"event": "init", "conversation_id": "burst1"}) + "\\n" +
                json.dumps({"event": "step_update", "step_update": {"step_type": "agent_response", "text_delta": "A"}}) + "\\n" +
                json.dumps({"event": "step_update", "step_update": {"step_type": "agent_response", "text_delta": "B"}}) + "\\n" +
                json.dumps({"event": "step_update", "step_update": {"step_type": "agent_response", "text_delta": "C"}}) + "\\n"
            )
            sys.stdout.write(burst)
            sys.stdout.flush()
            time.sleep(0.8)
            print(json.dumps({"event": "result", "result": {"status": "OK"}}), flush=True)
        """)
        client = agy_client.AntigravityClient(command=fake)
        got = []
        t0 = time.monotonic()
        with client.chat.completions.create(
            model="gemini", messages=[{"role": "user", "content": "burst"}], stream=True, timeout=10
        ) as stream:
            for ch in stream:
                if ch.choices[0].delta.content:
                    got.append((ch.choices[0].delta.content, time.monotonic() - t0))
        self.assertEqual([c for c, _ in got], ["A", "B", "C"])
        # All 3 burst chunks must arrive within 0.35s (well before the 0.8s sleep or a 0.5s stall)
        self.assertLess(got[-1][1], 0.35, f"Burst chunks stalled: {got}")

    def test_sync_timeout_kills_process_group(self):
        # Regression test: sync _run_sync_process must kill the whole process group on timeout.
        pid_file = Path(self.tmp.name) / "grandchild.pid"
        fake = self._make_fake_agy(f"""
            import subprocess, sys, time
            _ = sys.stdin.readline()
            child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
            open({str(pid_file)!r}, "w").write(str(child.pid))
            time.sleep(30)
        """)
        t0 = time.monotonic()
        with self.assertRaises(TimeoutError):
            agy_client._run_sync_process([fake], "hi\n", self.tmp.name, 0.6)
        elapsed = time.monotonic() - t0
        self.assertLess(elapsed, 4.0)
        if pid_file.exists():
            gc_pid = int(pid_file.read_text().strip())
            time.sleep(0.2)
            with self.assertRaises(ProcessLookupError):
                os.kill(gc_pid, 0)


if __name__ == "__main__":
    unittest.main()
