#!/usr/bin/env python3
"""The build matrix from the module registry of the pinned Build SDK.

  python3 ci/matrix.py <sdk-dir> [--select KEYS] [--github-output FILE]

Registry: the `module` of every package in the set locks of the SDK
(scripts/dist/skadi_module.py: SETS, fingerprints); nothing is listed in the
workflow. One job per `set:module` (the kernel included) and, for a full
build, one `set:*` job per set: the whole set composed, its ELF audit and
compatibility checks unchanged; its module digests are the reference the
aggregation compares every separately built module with.

--select: empty or "all" = full build; otherwise comma-separated `set:module`
keys or set names (every module of the set). A selection is a partial build:
no set jobs, never a release candidate.
"""
import argparse
import json
from pathlib import Path
import re
import sys


def load_registry(sdk):
    sys.path.insert(0, str(Path(sdk) / "scripts/dist"))
    import skadi_module as SM  # noqa: E402  (the SDK's own registry code)
    sets = list(SM.SETS)
    keys = sorted(SM.fingerprints(sets), key=lambda k: (sets.index(k.split(":")[0]), k))
    return sets, keys


def slug(key):
    # Artifact names allow no ':'.
    return key.replace(":", "--").replace("*", "set")


def plan(sdk, select=""):
    sets, keys = load_registry(sdk)
    wanted = [w.strip() for w in (select or "").split(",") if w.strip()]
    full = not wanted or wanted == ["all"]
    if full:
        chosen = keys
    else:
        chosen, unknown = [], []
        for item in wanted:
            if not re.fullmatch(r"[a-z0-9.-]+(:[a-z0-9.-]+)?", item):
                raise SystemExit(f"MATRIX_FAIL invalid selection item {item!r}")
            match = [k for k in keys if k == item or k.split(":")[0] == item]
            if not match:
                unknown.append(item)
            chosen += [k for k in match if k not in chosen]
        if unknown:
            raise SystemExit(f"MATRIX_FAIL not in the registry: {unknown}")
        chosen = [k for k in keys if k in chosen]
        full = chosen == keys
    include = [{"kind": "module", "key": k, "set": k.split(":")[0], "module": k.split(":")[1],
                "slug": slug(k)} for k in chosen]
    if full:
        include += [{"kind": "set", "key": f"{s}:*", "set": s, "module": "*",
                     "slug": slug(f"{s}:*")} for s in sets]
    return {"scope": "full" if full else "partial", "sets": sets, "expected": chosen,
            "include": include}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("sdk", type=Path)
    parser.add_argument("--select", default="")
    parser.add_argument("--github-output", type=Path)
    args = parser.parse_args()
    result = plan(args.sdk, args.select)
    matrix = json.dumps({"include": result["include"]}, separators=(",", ":"))
    if args.github_output:
        with open(args.github_output, "a") as stream:
            stream.write(f"matrix={matrix}\nscope={result['scope']}\n")
    print(json.dumps(result, indent=1))
    print(f"MATRIX_OK scope={result['scope']} jobs={len(result['include'])}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
