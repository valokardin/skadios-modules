#!/usr/bin/env python3
"""Run one build command and record its resources (runner evidence).

  python3 ci/measure.py --root R --out OUT --key KEY --evidence FILE -- cmd...
  python3 ci/measure.py summary <evidence-dir>

Records: free space of the build root's filesystem before the build, the
peak additional disk use while it runs (sampled every second), the package
cache size, the size of what the job built (from OUT/candidates.json: the
module's payload and verity tree, the kernel files, or every module of a
set), the duration and the command's exit code. Exits with that code.
"""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import threading
import time


def used(path):
    usage = shutil.disk_usage(path)
    return usage.total - usage.free


def tree_size(path):
    total = 0
    for base, _, files in os.walk(path):
        for name in files:
            try:
                total += os.lstat(os.path.join(base, name)).st_size
            except OSError:
                pass
    return total


def built_size(out, key):
    candidates = Path(out) / "candidates.json"
    if not candidates.is_file():
        return None
    data = json.loads(candidates.read_text())
    set_name, module = key.split(":")
    if module == "kernel":
        files = [Path(out) / "kernel/bzImage", Path(out) / "kernel/modules.erofs"]
        return sum(f.stat().st_size for f in files if f.is_file())
    entries = [e for k, e in data["modules"].items()
               if module == "*" and e["set"] == set_name or k == key]
    return sum(e["payload"]["size"] + e["verity"]["tree_size"] for e in entries)


def summary(evidence):
    """One table of every job's resources.json (downloaded evidence-* dirs)."""
    rows = []
    for path in sorted(Path(evidence).glob("*/resources.json")):
        rows.append(json.loads(path.read_text()))
    rows.sort(key=lambda r: r["key"])
    (Path(evidence) / "resources-summary.json").write_text(
        json.dumps(rows, indent=1, sort_keys=True) + "\n")
    mib = 1 << 20
    print("| job | exit | seconds | free before MiB | peak disk MiB | package cache MiB | built MiB |")
    print("|---|---|---|---|---|---|---|")
    for r in rows:
        built = "-" if r["built_bytes"] is None else r["built_bytes"] // mib
        print(f"| {r['key']} | {r['exit_code']} | {r['duration_seconds']} | "
              f"{r['free_bytes_before'] // mib} | {r['peak_disk_use_bytes'] // mib} | "
              f"{r['package_cache_bytes'] // mib} | {built} |")
    print(f"MEASURE_SUMMARY jobs={len(rows)}")
    return 0


def main():
    if sys.argv[1:2] == ["summary"] and len(sys.argv) == 3:
        return summary(sys.argv[2])
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--key", required=True)
    parser.add_argument("--evidence", type=Path, required=True)
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    if not command:
        raise SystemExit("measure: no command")
    args.root.mkdir(parents=True, exist_ok=True)
    start_used = used(args.root)
    free_before = shutil.disk_usage(args.root).free
    peak = [start_used]
    done = threading.Event()

    def sample():
        while not done.wait(1.0):
            peak[0] = max(peak[0], used(args.root))

    sampler = threading.Thread(target=sample, daemon=True)
    started = time.monotonic()
    sampler.start()
    code = subprocess.run(command).returncode
    done.set()
    sampler.join()
    peak[0] = max(peak[0], used(args.root))
    record = {
        "key": args.key,
        "exit_code": code,
        "duration_seconds": round(time.monotonic() - started, 1),
        "free_bytes_before": free_before,
        "peak_disk_use_bytes": peak[0] - start_used,
        "package_cache_bytes": tree_size(args.root / "cache/arch/pkg"),
        "built_bytes": built_size(args.out, args.key) if code == 0 else None,
    }
    args.evidence.parent.mkdir(parents=True, exist_ok=True)
    args.evidence.write_text(json.dumps(record, indent=1, sort_keys=True) + "\n")
    print("MEASURE " + json.dumps(record, sort_keys=True), flush=True)
    return code


if __name__ == "__main__":
    sys.exit(main())
