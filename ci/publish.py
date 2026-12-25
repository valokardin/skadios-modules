#!/usr/bin/env python3
"""Publish the CI-built files of a release list (ADR-019).

  python3 ci/publish.py release/assets.json <work dir>

The list is written by the owner's signing tool and committed by the owner:
  {"schema": "skadi.release-assets/1", "run_id": N, "release": "targets-N",
   "assets": [{"name": "<sha256>.<target>", "sha256", "size", "key", "file"}]}
Every asset is taken from the artifact image-<slug> of that run and uploaded
only if its size and SHA-256 are the listed ones. An existing asset is never
replaced: the same digest is done already, another one is an error. Nothing
is signed here; Ordnos trusts the TUF metadata, not this release.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

SCHEMA = "skadi.release-assets/1"
FILES = {"payload.erofs", "verity.tree"}


def fail(message):
    raise SystemExit(f"PUBLISH_FAIL {message}")


def load(path):
    doc = json.loads(Path(path).read_text())
    if set(doc) != {"schema", "run_id", "release", "assets"} or doc["schema"] != SCHEMA:
        fail("not a release list")
    if type(doc["run_id"]) is not int or not re.fullmatch(r"targets-[1-9][0-9]*", doc["release"]):
        fail("run_id or release")
    names = set()
    for a in doc["assets"]:
        if set(a) != {"name", "sha256", "size", "key", "file"} \
                or not re.fullmatch(r"[0-9a-f]{64}", a["sha256"]) \
                or not re.fullmatch(re.escape(a["sha256"]) + r"\.module-[a-z0-9.-]+", a["name"]) \
                or not re.fullmatch(r"[a-z0-9-]+:[a-z0-9.-]+", a["key"]) \
                or a["file"] not in FILES or type(a["size"]) is not int or a["name"] in names:
            fail(f"asset {a.get('name')}")
        names.add(a["name"])
    return doc


def sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def missing(doc, existing):
    """The assets to upload; existing: {name: (size, "sha256:<digest>" or None)}."""
    todo = []
    for a in doc["assets"]:
        if a["name"] not in existing:
            todo.append(a)
        elif existing[a["name"]] != (a["size"], f"sha256:{a['sha256']}"):
            fail(f"{a['name']} exists with other bytes: {existing[a['name']]}")
    return todo


def gh(*args, capture=False):
    return subprocess.run(["gh", *args], check=True, text=True, stdout=subprocess.PIPE
                          if capture else None).stdout


def main():
    doc, work = load(sys.argv[1]), Path(sys.argv[2])
    repo = os.environ["GITHUB_REPOSITORY"]
    release = json.loads(gh("api", f"repos/{repo}/releases/tags/{doc['release']}", capture=True))
    pages = json.loads(gh("api", "--paginate", "--slurp",
                          f"repos/{repo}/releases/{release['id']}/assets?per_page=100",
                          capture=True))
    existing = {a["name"]: (a["size"], a.get("digest")) for page in pages for a in page}
    todo = missing(doc, existing)
    for key in sorted({a["key"] for a in todo}):
        folder = work / key.replace(":", "--")
        gh("run", "download", str(doc["run_id"]), "-R", repo, "-n",
           f"image-{key.replace(':', '--')}", "-D", str(folder))
        for a in (a for a in todo if a["key"] == key):
            path = folder / a["file"]
            if path.stat().st_size != a["size"] or sha256(path) != a["sha256"]:
                fail(f"{key} {a['file']}: the run built other bytes than the owner signed")
            named = folder / a["name"]
            path.rename(named)
            gh("release", "upload", doc["release"], str(named), "-R", repo)
            print(f"PUBLISHED {a['name']} size={a['size']}", flush=True)
        shutil.rmtree(folder)
    print(f"PUBLISH_OK release={doc['release']} assets={len(doc['assets'])} uploaded={len(todo)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
