#!/usr/bin/env python3
"""Per-job parts of the build matrix and their aggregation (SKADI-DIST-001).

  python3 ci/parts.py fragment <sdk> <digests-dir> --key KEY --dest DIR
  python3 ci/parts.py aggregate <sdk> <parts-dir> --pin ci/sdk.json \
      [--select KEYS] --dest DIR

fragment: the digests-only output of one job (skadi_module.py digests,
verified) reduced to what the job is for.
  - `set:module`: part.json with the module's candidate entry (or, for
    `set:kernel`, the kernel record) and its unsigned descriptor body. The
    job composed the module with its dependency closure (compose --modules);
    the closure's entries are dropped.
  - `set:*`: part.json next to the set's whole digests output (candidates of
    the full composition: every module, the set's ELF audit, the kernel).

aggregate: every expected part present exactly once, one SDK, one source
commit, one module-builder, each set's lock (snapshot) equal to the SDK's;
for a full build every separately built module equal, field by field and
descriptor body byte for byte, to the same module of its set's full
composition, and every module of a set covered by its own job. Writes the
canonical candidates.json (the bytes a single job building all sets writes)
with the descriptor bodies and DIGESTS-ONLY, then verifies it with the SDK.
A partial build writes PARTIAL.json and no candidates.json: it can never be
admitted as a release candidate.
"""
import argparse
import json
from pathlib import Path
import shutil
import sys

PART = "part.json"
SCHEMA = "skadios-modules.part/1"


def sdk_modules(sdk):
    sys.path.insert(0, str(Path(sdk) / "scripts/dist"))
    import common as C  # noqa: E402
    import skadi_module as SM  # noqa: E402
    return C, SM


def body_path(root, set_name, module):
    return Path(root) / "modules" / set_name / module / "descriptor.body.json"


def fragment(sdk, digests, key, dest):
    C, SM = sdk_modules(sdk)
    digests, dest = Path(digests), Path(dest)
    problems = SM.verify(digests)
    if problems or not (digests / SM.DIGESTS_ONLY).is_file():
        raise SystemExit(f"PARTS_FAIL {key}: not a verified digests-only output: {problems[:3]}")
    candidates = json.loads((digests / "candidates.json").read_text())
    set_name, module = key.split(":")
    if sorted(candidates["sets"]) != [set_name]:
        raise SystemExit(f"PARTS_FAIL {key}: built sets {sorted(candidates['sets'])}")
    common = {"schema": SCHEMA, "key": key, "set": set_name, "module": module,
              "source": candidates["source"], "sdk": candidates["sdk"],
              "builder": candidates["builder"],
              "lock_set_sha256": candidates["sets"][set_name]["lock_set_sha256"]}
    if dest.exists():
        shutil.rmtree(dest)
    if module == "*":
        shutil.copytree(digests, dest)
        part = dict(common, kind="set", candidates_sha256=C.sha256_file(digests /
                                                                       "candidates.json"))
    elif module == "kernel":
        if not candidates.get("kernel"):
            raise SystemExit(f"PARTS_FAIL {key}: no kernel record")
        dest.mkdir(parents=True)
        kernel = {k: v for k, v in candidates["kernel"].items() if k != "sets"}
        part = dict(common, kind="kernel", kernel=kernel,
                    closure=candidates["sets"][set_name]["modules"])
    else:
        entry = candidates["modules"].get(key)
        if entry is None:
            raise SystemExit(f"PARTS_FAIL {key}: the job did not build {key}")
        body = body_path(digests, set_name, module)
        target = body_path(dest, set_name, module)
        target.parent.mkdir(parents=True)
        shutil.copyfile(body, target)
        part = dict(common, kind="module", entry=entry,
                    closure=candidates["sets"][set_name]["modules"])
    dest.mkdir(parents=True, exist_ok=True)
    (dest / PART).write_bytes(C.canonical(part))
    return part


def load_parts(parts_dir):
    parts, problems = {}, []
    for path in sorted(Path(parts_dir).glob(f"*/{PART}")):
        part = json.loads(path.read_text())
        if part.get("schema") != SCHEMA:
            problems.append(f"{path.parent.name}: schema")
            continue
        if part["key"] in parts:
            problems.append(f"duplicate part {part['key']}")
            continue
        parts[part["key"]] = (part, path.parent)
    return parts, problems


def aggregate(sdk, parts_dir, pin, select, dest):
    C, SM = sdk_modules(sdk)
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import matrix  # noqa: E402
    planned = matrix.plan(sdk, select)
    expected = [j["key"] for j in planned["include"]]
    parts, problems = load_parts(parts_dir)
    missing = sorted(set(expected) - set(parts))
    extra = sorted(set(parts) - set(expected))
    if missing:
        problems.append(f"missing parts: {missing}")
    if extra:
        problems.append(f"unexpected parts: {extra}")
    pin = json.loads(Path(pin).read_text())
    want_sdk = f"{pin['version']} sha256:{pin['sha256']}"
    builder = C.builder_lock()["set_sha256"]
    sources = {json.dumps(p["source"], sort_keys=True) for p, _ in parts.values()}
    if len(sources) > 1:
        problems.append(f"parts from {len(sources)} source commits")
    for key, (part, _) in sorted(parts.items()):
        if part["sdk"] != want_sdk:
            problems.append(f"{key}: SDK {part['sdk']}, pinned {want_sdk}")
        if part["builder"] != builder:
            problems.append(f"{key}: module-builder {part['builder']}, SDK {builder}")
        lock = json.loads((Path(sdk) / SM.SETS[part["set"]]["lock"]).read_text())
        if part["lock_set_sha256"] != lock["set_sha256"]:
            problems.append(f"{key}: lock {part['lock_set_sha256']} is not the SDK's "
                            f"{part['set']} lock")
    if problems:
        raise SystemExit("AGGREGATE_FAIL " + "; ".join(problems))
    dest = Path(dest)
    if dest.exists() and any(dest.iterdir()):
        raise SystemExit(f"AGGREGATE_FAIL {dest} is not empty")
    dest.mkdir(parents=True, exist_ok=True)
    modules = {k: v for k, v in parts.items() if v[0]["kind"] != "set"}
    if planned["scope"] == "partial":
        summary = {"scope": "partial", "release_candidate": False,
                   "compatibility": "not checked: no set composition in a partial build",
                   "source": next(iter(parts.values()))[0]["source"], "sdk": want_sdk,
                   "builder": builder,
                   "parts": {k: v[0].get("entry") or v[0].get("kernel")
                             for k, v in sorted(modules.items())}}
        (dest / "PARTIAL.json").write_bytes(C.canonical(summary))
        for key, (part, path) in modules.items():
            if part["kind"] == "module":
                target = body_path(dest, part["set"], part["module"])
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(body_path(path, part["set"], part["module"]), target)
        return None, summary
    # Full: the sets' own compositions are the reference.
    merged = None
    for set_name in planned["sets"]:
        part, path = parts[f"{set_name}:*"]
        data = (path / "candidates.json").read_bytes()
        if C.sha256_file(path / "candidates.json") != part["candidates_sha256"]:
            problems.append(f"{set_name}: candidates.json differs from its part record")
        # The set's digests output as the job verified it (without part.json).
        check = dest.parent / f".verify-{set_name}"
        if check.exists():
            shutil.rmtree(check)
        shutil.copytree(path, check, ignore=shutil.ignore_patterns(PART))
        problems += [f"{set_name}: {p}" for p in SM.verify(check)]
        shutil.rmtree(check)
        candidates = json.loads(data)
        if merged is None:
            merged = {k: candidates[k] for k in ("schema", "source", "sdk", "builder")}
            merged.update(sets={}, modules={}, kernel=None, uki=None)
        for field in ("schema", "source", "sdk", "builder"):
            if candidates[field] != merged[field]:
                problems.append(f"{set_name}: {field} differs between sets")
        if candidates.get("uki"):
            problems.append(f"{set_name}: a UKI in CI")
        merged["sets"][set_name] = candidates["sets"][set_name]
        for key, entry in candidates["modules"].items():
            if key in merged["modules"]:
                problems.append(f"duplicate module {key}")
            merged["modules"][key] = entry
            target = body_path(dest, entry["set"], entry["id"])
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(body_path(path, entry["set"], entry["id"]), target)
            own = modules.get(key)
            if own is None:
                problems.append(f"{key}: in the {set_name} composition, built by no job")
            elif own[0]["entry"] != entry:
                fields = sorted(f for f in entry if own[0]["entry"].get(f) != entry[f])
                problems.append(f"{key}: separate build differs from the set build: {fields}")
            elif not body_path(own[1], entry["set"], entry["id"]).is_file():
                problems.append(f"{key}: its part has no descriptor body")
            elif body_path(own[1], entry["set"], entry["id"]).read_bytes() != \
                    body_path(path, entry["set"], entry["id"]).read_bytes():
                problems.append(f"{key}: descriptor body differs from the set build")
        kernel = candidates.get("kernel")
        own = modules.get(f"{set_name}:kernel")
        if kernel:
            record = {k: v for k, v in kernel.items() if k != "sets"}
            if own is None or own[0]["kernel"] != record:
                problems.append(f"{set_name}:kernel: separate build differs from the set build")
            try:
                merged["kernel"] = SM.merge_kernel(merged["kernel"], set_name, kernel)
            except C.DistError as error:
                problems.append(str(error))
        elif own is not None:
            problems.append(f"{set_name}:kernel built alone, absent from the set build")
    for key in modules:
        if key not in merged["modules"] and not key.endswith(":kernel"):
            problems.append(f"{key}: built alone, absent from its set build")
    if problems:
        raise SystemExit("AGGREGATE_FAIL " + "; ".join(problems[:30]))
    (dest / "candidates.json").write_bytes(C.canonical(merged))
    (dest / SM.DIGESTS_ONLY).write_text("unsigned descriptor bodies and digests only\n")
    problems = SM.verify(dest)
    if problems:
        raise SystemExit("AGGREGATE_FAIL merged output: " + "; ".join(problems[:20]))
    return C.sha256_file(dest / "candidates.json"), merged


def main():
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("fragment")
    p.add_argument("sdk", type=Path)
    p.add_argument("digests", type=Path)
    p.add_argument("--key", required=True)
    p.add_argument("--dest", type=Path, required=True)
    p = sub.add_parser("aggregate")
    p.add_argument("sdk", type=Path)
    p.add_argument("parts", type=Path)
    p.add_argument("--pin", type=Path, required=True)
    p.add_argument("--select", default="")
    p.add_argument("--dest", type=Path, required=True)
    args = parser.parse_args()
    if args.command == "fragment":
        part = fragment(args.sdk, args.digests, args.key, args.dest)
        print(f"PARTS_FRAGMENT_OK key={part['key']} kind={part['kind']}")
        return 0
    digest, result = aggregate(args.sdk, args.parts, args.pin, args.select, args.dest)
    if digest is None:
        print(f"AGGREGATE_PARTIAL parts={len(result['parts'])} release_candidate=false")
    else:
        print(f"AGGREGATE_OK candidates={digest} modules={len(result['modules'])} "
              f"sets={','.join(result['sets'])}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
