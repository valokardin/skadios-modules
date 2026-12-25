#!/usr/bin/env python3
"""Zone Z0 checks of skadios-modules (SKADI-DIST-001, ADR-012 §3, §10):
workflows are JSON (YAML 1.2 subset); every action is pinned to a commit and
on the allowlist; read-only permissions; no pull_request_target; no secrets;
no event data expanded into a shell; ci/sdk.json well-formed; matrix jobs
take their matrix from the plan job (the SDK's module registry, never a list
written here), run with fail-fast false and a max-parallel limit.
  python3 ci/lint.py [repo-dir]
"""
import json
from pathlib import Path
import re
import sys

ALLOWED_ACTIONS = {"actions/checkout", "actions/upload-artifact", "actions/download-artifact"}
TRIGGERS = {"push", "workflow_dispatch", "schedule", "pull_request"}
# ADR-019: the one job that may write (release assets), with these exact
# bounds: only a push of the owner's list to the branch `release`, in the
# environment `release`, running nothing but ci/publish.py.
PUBLISH = "publish.yml"
PUBLISH_ON = {"push": {"branches": ["release"], "paths": ["release/assets.json"]}}
PUBLISH_PERMISSIONS = {"actions": "read", "contents": "write"}
TOKEN = "${{ github.token }}"
# ADR-019 §3.1: corresponding source, collected from upstream by ci/sources.py.
# The job that downloads holds the token only in its upload step.
SOURCES = "sources.yml"
SOURCES_ON = {"push": {"branches": ["release"], "paths": ["release/sources.json", "ci/sources.py"]}}


def sources_problems(doc):
    jobs, problems = doc.get("jobs", {}), []
    if doc.get("on") != SOURCES_ON or list(jobs) != ["plan", "collect", "index"]:
        return ["sources: only on a push of release/sources.json to `release`; plan, collect, index"]
    for name, job in jobs.items():
        writes = name != "plan"
        if (job.get("permissions"), job.get("environment")) != (
                ({"contents": "write"}, "release") if writes else (None, None)):
            problems.append(f"sources: {name}: permissions or environment")
        for step in job["steps"]:
            run = step.get("run", "")
            if "github.token" in json.dumps(step) and not re.fullmatch(
                    r'set -euo pipefail\npython3 ci/sources\.py (upload|index) '
                    r'release/sources\.json "\$RUNNER_TEMP/sources"', run):
                problems.append(f"sources: {name}: token in {step.get('name')}")
    return problems


def publish_problems(doc):
    jobs = doc.get("jobs", {})
    if doc.get("on") != PUBLISH_ON or list(jobs) != ["publish"]:
        return ["publish: only on a push of release/assets.json to `release`, one job"]
    job, problems = jobs["publish"], []
    if job.get("environment") != "release" or job.get("permissions") != PUBLISH_PERMISSIONS:
        problems.append("publish: environment release, contents: write and actions: read")
    if len(job.get("steps", [])) != 2 or "ci/publish.py release/assets.json" not in \
            job["steps"][-1].get("run", ""):
        problems.append("publish: checkout and ci/publish.py only")
    return problems


def load(path):
    text = "".join(line for line in Path(path).read_text().splitlines(True)
                   if not line.lstrip().startswith("#"))
    return json.loads(text)


def strings(value):
    if isinstance(value, dict):
        for k, v in value.items():
            yield from strings(k)
            yield from strings(v)
    elif isinstance(value, list):
        for v in value:
            yield from strings(v)
    elif isinstance(value, str):
        yield value


# Contexts GitHub accepts at job level (docs: "Contexts", context
# availability). A wrong one makes the whole workflow invalid at push time,
# before any job runs (`runner.temp` in jobs.<id>.env did).
JOB_CONTEXTS = {"github", "needs", "strategy", "matrix", "inputs", "vars"}
JOB_KEYS = ("env", "strategy", "runs-on", "concurrency", "name", "timeout-minutes",
            "continue-on-error", "if")
EXPRESSION = re.compile(r"\$\{\{(.*?)\}\}")
NAMED = re.compile(r"(?<![\w.'])([A-Za-z_][\w-]*)(?=\s*(\(|\.|\[|\s|$|\)|\|\||&&|==|!=|,))")
LITERALS = {"true", "false", "null"}


def named_values(text):
    """The context names an expression uses (functions and literals left out)."""
    found = set()
    for expr in EXPRESSION.findall(text):
        expr = re.sub(r"'[^']*'", "''", expr)
        for m in NAMED.finditer(expr):
            if m.group(2) != "(" and m.group(1) not in LITERALS:
                found.add(m.group(1))
    return found


def job_context_problems(name, job):
    problems = []
    for key in JOB_KEYS:
        if key not in job:
            continue
        text = job[key] if isinstance(job[key], str) else json.dumps(job[key])
        if key == "if" and "${{" not in text:
            text = "${{ " + text + " }}"
        bad = named_values(text) - JOB_CONTEXTS
        if bad:
            problems.append(f"{name}: {key} uses contexts not available at job level: "
                            f"{sorted(bad)}")
    return problems


def check_workflow(path):
    problems = []
    doc = load(path)
    on = doc.get("on", {})
    publish = Path(path).name == PUBLISH
    sources = Path(path).name == SOURCES
    writer = publish or sources
    if publish:
        problems += publish_problems(doc)
    if sources:
        problems += sources_problems(doc)
    unknown = set(on) - TRIGGERS
    if unknown:
        problems.append(f"triggers not allowed: {sorted(unknown)}")
    if doc.get("permissions") != {"contents": "read"}:
        problems.append("top-level permissions must be exactly contents: read")
    for name, job in doc.get("jobs", {}).items():
        problems += job_context_problems(name, job)
        if "self-hosted" in json.dumps(job.get("runs-on", "")):
            problems.append(f"{name}: self-hosted runner")
        strategy = job.get("strategy")
        if strategy is not None:
            if strategy.get("fail-fast") is not False:
                problems.append(f"{name}: matrix needs fail-fast: false")
            if "max-parallel" not in strategy:
                problems.append(f"{name}: matrix needs max-parallel")
            if strategy.get("matrix") != "${{ fromJSON(needs.plan.outputs.matrix) }}":
                problems.append(f"{name}: the matrix must come from the plan job (registry)")
        if not writer and "permissions" in job and job["permissions"] != {"contents": "read"}:
            problems.append(f"{name}: job permissions widened")
        if "pull_request" in on and set(on) != {"pull_request"}:
            problems.append("pull_request workflows run nothing else (Z0)")
        for step in job.get("steps", []):
            uses = step.get("uses")
            if uses:
                match = re.fullmatch(r"([\w.-]+/[\w.-]+)@([0-9a-f]{40})", uses)
                if not match:
                    problems.append(f"{name}: action not pinned to a commit: {uses}")
                elif match[1] not in ALLOWED_ACTIONS:
                    problems.append(f"{name}: action not allowed: {match[1]}")
                if match and match[1] == "actions/upload-artifact" and not re.fullmatch(
                        r"\$\{\{ runner\.temp \}\}/(digests|evidence|image)",
                        str(step.get("with", {}).get("path", ""))):
                    # Public artifacts: digests, runner evidence and the image
                    # ci/image.py copied for an admitted module (ADR-019).
                    problems.append(f"{name}: upload of something other than digests/evidence/image")
                if match and match[1] == "actions/download-artifact" and not re.fullmatch(
                        r"\$\{\{ runner\.temp \}\}/(parts|evidence)",
                        str(step.get("with", {}).get("path", ""))):
                    problems.append(f"{name}: download outside parts/evidence")
                if match and match[1] == "actions/checkout" and \
                        step.get("with", {}).get("persist-credentials") is not False:
                    problems.append(f"{name}: checkout must not persist credentials")
            run = step.get("run", "")
            if "${{" in run:
                problems.append(f"{name}: expression expanded into a shell: {step.get('name')}")
    for text in strings(doc):
        if "github.token" in text and not (writer and text == TOKEN):
            problems.append("github.token outside the publish job")
        if re.search(r"\bsecrets\.|GITHUB_TOKEN|ACTIONS_RUNTIME_TOKEN", text):
            problems.append(f"secret referenced: {text[:60]}")
        if "actions/cache" in text:
            problems.append("caches are not used")
    return problems


def main():
    repo = Path(sys.argv[1] if len(sys.argv) > 1 else ".")
    problems = []
    for path in sorted((repo / ".github/workflows").glob("*")):
        problems += [f"{path.name}: {p}" for p in check_workflow(path)]
    pin = json.loads((repo / "ci/sdk.json").read_text())
    if set(pin) != {"version", "url", "sha256"} or not re.fullmatch(r"sdk-[1-9][0-9]*",
                                                                  pin["version"]):
        problems.append("ci/sdk.json: version, url, sha256")
    if not (pin["sha256"] == "UNPUBLISHED" or re.fullmatch(r"[0-9a-f]{64}", pin["sha256"])):
        problems.append("ci/sdk.json: sha256")
    publish = json.loads((repo / "ci/publish.json").read_text())
    if publish.get("modules") != sorted(set(publish.get("modules", [None]))):
        problems.append("ci/publish.json: a sorted list of modules")
    for p in problems:
        print(f"LINT_FAIL {p}")
    if problems:
        return 1
    print("LINT_OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
