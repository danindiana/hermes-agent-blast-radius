#!/usr/bin/env python3
"""Aggregate `perf trace` text output into per-syscall counts (and per-comm), excluding runc setup comms.
usage: extract_syscalls.py trace.txt [more traces...] > counts.json"""
import collections
import json
import re
import sys

pat = re.compile(r"\s(\S+?)/(\d+)\s+(?:\.\.\.\s+\[continued\]:\s+)?([a-z_0-9]+)\(")
cont = re.compile(r"\[continued\]:\s+([a-z_0-9]+)\(")


def parse_trace_lines(lines):
    counts = collections.Counter()
    comms = collections.defaultdict(set)
    runc = collections.Counter()
    for line in lines:
        m = pat.search(line)
        if not m:
            continue
        comm, _pid, sc = m.groups()
        if sc in ("continued",):
            m2 = cont.search(line)
            sc = m2.group(1) if m2 else sc
        if comm.startswith("runc") or comm.startswith(":") or comm == "":
            runc[sc] += 1
            continue
        counts[sc] += 1
        comms[sc].add(comm)
    return {
        "syscalls": {k: {"count": v, "comms": sorted(comms[k])[:6]} for k, v in sorted(counts.items())},
        "runc_init_only": dict(runc),
    }


def main(argv=None):
    paths = sys.argv[1:] if argv is None else argv
    if not paths:
        print("usage: extract_syscalls.py trace.txt [more traces...] > counts.json", file=sys.stderr)
        return 2

    def _iter_lines():
        for path in paths:
            if path == "-":
                yield from sys.stdin
            else:
                with open(path, encoding="utf-8", errors="replace") as fh:
                    yield from fh

    json.dump(parse_trace_lines(_iter_lines()), sys.stdout, indent=1)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
