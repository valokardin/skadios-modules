#!/usr/bin/env python3
"""Download the Build SDK named in ci/sdk.json, refuse it unless its SHA-256
is the pinned one, then let the SDK's own `skadi_module.py unpack` check
every file against SDK-MANIFEST.json (SKADI-DIST-001, ADR-013).

  python3 ci/fetch-sdk.py ci/sdk.json <dest>
"""
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import urllib.request


def main():
    pin = json.loads(Path(sys.argv[1]).read_text())
    dest = Path(sys.argv[2])
    if not re.fullmatch(r"[0-9a-f]{64}", pin.get("sha256", "")):
        print("SDK_FETCH_FAIL ci/sdk.json has no published SHA-256", file=sys.stderr)
        return 1
    if not pin["url"].startswith("https://"):
        print("SDK_FETCH_FAIL the SDK URL must be https", file=sys.stderr)
        return 1
    with tempfile.TemporaryDirectory() as temp:
        archive = Path(temp) / Path(pin["url"]).name
        with urllib.request.urlopen(pin["url"], timeout=300) as response, \
                open(archive, "wb") as out:
            while block := response.read(1 << 20):
                out.write(block)
        digest = hashlib.sha256(archive.read_bytes()).hexdigest()
        if digest != pin["sha256"]:
            print(f"SDK_FETCH_FAIL sha256 {digest} != pinned {pin['sha256']}", file=sys.stderr)
            return 1
        # The archive is now the pinned one: its own tool verifies the tree.
        probe = Path(temp) / "probe"
        probe.mkdir()
        subprocess.run(["tar", "--zstd", "-x", "-f", archive, "-C", probe,
                        "sdk/scripts/dist/skadi_module.py", "sdk/scripts/dist/common.py",
                        "sdk/build/skadi_arch.py", "sdk/build/arch/locks/module-builder.lock.json",
                        "sdk/build/dist/sdk.toml", "sdk/build/dist/bootstrap.toml"], check=True)
        dest.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run([sys.executable, probe / "sdk/scripts/dist/skadi_module.py", "unpack",
                        archive, "--sha256", pin["sha256"], "--dest", dest], check=True)
    print(f"SDK_FETCH_OK version={pin['version']} sha256={pin['sha256']} dest={dest}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
