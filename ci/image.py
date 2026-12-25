#!/usr/bin/env python3
"""The image of one module admitted for distribution (ADR-019).

  python3 ci/image.py <build output> --key <set:module> --dest <dir>

ci/publish.json lists the keys whose licences the owner admitted. For such a
module, its unsigned payload and verity tree are copied to --dest for the
artifact `image-<slug>`; for any other module nothing leaves the runner.
The bytes are published only if the owner's release list names their SHA-256
(ci/publish.py), and trusted only through the owner's TUF signature.
"""
import argparse
import hashlib
import json
from pathlib import Path
import shutil
import sys

FILES = ("payload.erofs", "verity.tree")


def admitted(path):
    doc = json.loads(Path(path).read_text())
    keys = doc.get("modules")
    if set(doc) != {"modules"} or keys != sorted(set(keys)) or any("*" in k for k in keys):
        raise SystemExit("IMAGE_FAIL ci/publish.json: a sorted list of set:module keys")
    return keys


def sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("out", type=Path)
    parser.add_argument("--key", required=True)
    parser.add_argument("--dest", type=Path, required=True)
    parser.add_argument("--list", type=Path,
                        default=Path(__file__).resolve().parent / "publish.json")
    args = parser.parse_args()
    if args.key not in admitted(args.list):
        print(f"IMAGE_NOT_ADMITTED {args.key}")
        return 0
    source = args.out / "modules" / Path(*args.key.split(":"))
    args.dest.mkdir(parents=True)
    for name in FILES:
        shutil.copyfile(source / name, args.dest / name)
        print(f"IMAGE {args.key} {name} sha256={sha256(args.dest / name)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
