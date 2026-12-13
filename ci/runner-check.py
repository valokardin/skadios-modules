#!/usr/bin/env python3
"""Evidence of the runner's isolation primitives, before anything is built
(SKADI-DIST-001 M6): unprivileged user namespaces, subordinate ID ranges
mapped through newuidmap/newgidmap (the path skadi_arch.py uses:
unshare --map-auto --map-root-user), mount and PID namespaces.
  python3 ci/runner-check.py <evidence.json>
Exit 1 if a primitive is missing; the evidence file is written either way.
"""
import getpass
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys


def run(argv):
    result = subprocess.run(argv, capture_output=True, text=True)
    return {"argv": argv, "exit": result.returncode,
            "out": result.stdout.strip()[-400:], "err": result.stderr.strip()[-400:]}


def read(path):
    try:
        return Path(path).read_text().strip()
    except OSError as error:
        return f"unreadable: {error.strerror}"


def main():
    user = getpass.getuser()
    evidence = {
        "kernel": platform.release(),
        "os_release": read("/etc/os-release").splitlines()[:4],
        "runner_image": os.environ.get("ImageOS", "") + " " + os.environ.get("ImageVersion", ""),
        "sysctl": {name: read(f"/proc/sys/{name.replace('.', '/')}") for name in (
            "kernel.unprivileged_userns_clone", "kernel.apparmor_restrict_unprivileged_userns",
            "user.max_user_namespaces")},
        "subuid": [l for l in read("/etc/subuid").splitlines() if l.startswith(user + ":")],
        "subgid": [l for l in read("/etc/subgid").splitlines() if l.startswith(user + ":")],
        "newuidmap": shutil.which("newuidmap"), "newgidmap": shutil.which("newgidmap"),
        "probes": {
            "userns": run(["unshare", "--user", "--map-root-user", "id", "-u"]),
            "subid_map": run(["unshare", "--map-auto", "--map-root-user", "cat",
                              "/proc/self/uid_map"]),
            "mount_pid": run(["unshare", "--map-auto", "--map-root-user", "--mount", "--pid",
                              "--fork", "--mount-proc", "sh", "-c",
                              "mount -t tmpfs t /mnt && echo $$"]),
        },
        "disk": run(["df", "-h", "--output=target,size,avail", "/", os.environ.get("RUNNER_TEMP", "/tmp")]),
    }
    p = evidence["probes"]
    lines = p["subid_map"]["out"].splitlines()
    checks = {
        "userns": p["userns"]["exit"] == 0 and p["userns"]["out"] == "0",
        # Two ranges: the user as root, then 65536 subordinate IDs.
        "subid_map": p["subid_map"]["exit"] == 0 and len(lines) >= 2
        and any(int(l.split()[2]) >= 65536 for l in lines),
        "mount_pid": p["mount_pid"]["exit"] == 0 and p["mount_pid"]["out"] == "1",
        "subordinate_ranges": bool(evidence["subuid"] and evidence["subgid"]),
        "id_mappers": bool(evidence["newuidmap"] and evidence["newgidmap"]),
    }
    evidence["checks"] = checks
    Path(sys.argv[1]).write_text(json.dumps(evidence, indent=1, sort_keys=True) + "\n")
    for name, ok in checks.items():
        print(f"RUNNER_CHECK {'OK' if ok else 'FAIL'} {name}")
    return 0 if all(checks.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
