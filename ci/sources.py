#!/usr/bin/env python3
"""Corresponding source of the published modules (ADR-019 §3.1).

  python3 ci/sources.py matrix  release/sources.json --github-output FILE
  python3 ci/sources.py collect release/sources.json <dir> --shard I/N
  python3 ci/sources.py upload  release/sources.json <dir>
  python3 ci/sources.py index   release/sources.json <dir>

release/sources.json (written by the owner's scripts/dist/sources.py) names
every package under a copyleft licence: the Arch package base, version and
its recipe, which lies beside the list as release/recipes/<name>.recipe.tar
(`git archive` of the named commit; Arch's server limits the rate of requests,
so runners do not ask it). `collect` makes one archive per base:
  recipe.tar            the Arch recipe at that commit: PKGBUILD (the build
                        script), .SRCINFO, patches, local files
  <file>                each upstream file, checked against the recipe's sums
  <repository>.tar.zst  each upstream git source at its tag or commit
  crates/*.crate        the crates of Cargo.lock, checked against it
  SOURCE.json           where each part came from
Nothing of a recipe or a source is executed: .SRCINFO is data. `index` checks
that the release holds every archive and uploads SOURCES.json, the list of
all packages with their licences, archives and SHA-256.
"""
import argparse
import bz2
import gzip
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
import time
import tomllib
import urllib.parse
import urllib.request

SCHEMA = "skadi.sources-list/1"
SHARDS = 12
PART = 1900 * 1024 ** 2  # GitHub: each release asset under 2 GiB
SIGNATURE = re.compile(r"\.(sig|asc|sign)(\?.*)?$")
CRATES = "registry+https://github.com/rust-lang/crates.io-index"
HASHES = {"sha256sums": "sha256", "sha512sums": "sha512", "b2sums": "blake2b",
          "sha384sums": "sha384", "sha1sums": "sha1", "md5sums": "md5"}


# Mozilla's Mercurial server gives no archives to scripts; the same tag is
# released as a file.
NSS = "hg+https://hg.mozilla.org/projects/nss"


# Where the server a recipe names is gone, refuses runners or answers with an
# error. What comes from here is checked like the original (checksum, commit
# or tag); MOVED_UNCHECKED: archives whose bytes the new home does not repeat.
MOVED = {
    "https://gmplib.org/download/gmp/": "https://ftp.gnu.org/gnu/gmp/",
    "https://git.gnu.org.ua/": "git://git.gnu.org.ua/",
    "https://git.0pointer.net/clone/libcanberra.git": "https://github.com/Distrotech/libcanberra",
}
MOVED_UNCHECKED = {
    "https://pagure.io/newt/archive/r0-52-25/newt-r0-52-25.tar.gz":
        "https://github.com/mlichvar/newt/archive/r0-52-25/newt-r0-52-25.tar.gz",
}
# Arch's own source package of a base, for some licences: recipe and sources.
ARCH_SOURCES = "https://sources.archlinux.org/sources/packages"


class SourceError(Exception):
    pass


def load(path):
    doc = json.loads(Path(path).read_text())
    if doc.get("schema") != SCHEMA or not re.fullmatch(r"sources-[1-9][0-9]*", doc["release"]):
        raise SystemExit("SOURCES_FAIL not a source list")
    names = [asset_name(p) for p in doc["bases"]]
    if len(names) != len(set(names)):
        raise SystemExit("SOURCES_FAIL two bases with one archive name")
    for p in doc["bases"]:
        if not re.fullmatch(r"[0-9a-f]{40}", p["commit"]) \
                or not re.fullmatch(r"[0-9a-f]{64}", p["recipe_sha256"]) \
                or not p["recipe"].startswith("https://gitlab.archlinux.org/"):
            raise SystemExit(f"SOURCES_FAIL {p['base']}: recipe or commit")
    return doc


def asset_name(package):
    """GitHub keeps only these characters in an asset name."""
    return re.sub(r"[^A-Za-z0-9._-]", ".", f"{package['base']}-{package['version']}") + ".src.tar"


def recipe_name(package):
    return asset_name(package).removesuffix(".src.tar") + ".recipe.tar"


def retry(action, tries=5):
    for n in range(tries):
        try:
            return action()
        except (OSError, subprocess.CalledProcessError) as error:
            detail = getattr(error, "stderr", None) or ""
            if n == tries - 1:
                raise SourceError(f"{error} {detail[-300:]}") from None
            # 429: the server's rate limit, over after a minute or so.
            time.sleep(90 if "429" in f"{error} {detail}" else 5 * 3 ** n)


def git(repo, *args, **options):
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0", GIT_CONFIG_GLOBAL="/dev/null", LC_ALL="C")
    return subprocess.run(["git", "-C", str(repo), *args], check=True, env=env, text=True,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, **options).stdout


def srcinfo(text):
    """(sources, {sums field: [values]}) of the x86_64 package."""
    fields = [tuple(line.strip().split(" = ", 1)) for line in text.splitlines()
              if " = " in line.strip()]
    sources, sums = [], {}
    for suffix in ("", "_x86_64"):
        found = [v for k, v in fields if k == "source" + suffix]
        for name in HASHES:
            values = [v for k, v in fields if k == name + suffix]
            if values and len(values) != len(found):
                raise SourceError(f"{name}{suffix}: {len(values)} sums, {len(found)} sources")
            sums.setdefault(name, []).extend(values or ["SKIP"] * len(found))
        sources += found
    return sources, sums


def split(source):
    """(file name or None, URL without fragment, fragment) of a source entry."""
    name, _, url = source.rpartition("::")
    url, _, fragment = url.partition("#")
    # makepkg: `?signed` stands before or after the fragment.
    return name or None, url.removesuffix("?signed"), fragment.removesuffix("?signed")


def expected(sums, index):
    """The strongest recorded checksum: (algorithm, value) or None."""
    for field, algorithm in HASHES.items():
        if sums[field][index] != "SKIP":
            return algorithm, sums[field][index]
    return None


def digest_of(path, algorithm):
    with open(path, "rb") as stream:
        return hashlib.file_digest(stream, algorithm).hexdigest()


def download(url, dest):
    def action():
        request = urllib.request.Request(url, headers={"User-Agent": "curl/8"})
        with urllib.request.urlopen(request, timeout=120) as response, open(dest, "wb") as out:
            shutil.copyfileobj(response, out, 1 << 20)
    # A superseded KDE release moves to the Attic.
    urls = [url]
    if url.startswith("https://download.kde.org/stable/"):
        urls.append(url.replace("/stable/", "/Attic/", 1))
    for candidate in urls:
        try:
            url = candidate
            return retry(action, 3 if len(urls) > 1 else 5)
        except SourceError as error:
            last = error
    raise last


def moved(url):
    return next((new + url[len(old):] for old, new in MOVED.items() if url.startswith(old)), url)


def is_archive(repo, ref, check):
    """makepkg's checksum of a git source is that of `git archive`. Which of
    the tree's .gitattributes counted depended on the packager's git: all,
    none, or all but the export ones."""
    attributes = repo / "info/attributes"
    attributes.parent.mkdir(exist_ok=True)
    for text, extra in (("", []), ("", ["--worktree-attributes"]), ("* -export-ignore\n", []),
                        ("* -export-ignore -export-subst\n", []), ("* -export-subst\n", [])):
        attributes.write_text(text)
        found = archive_digest(repo, ref, check[0], extra) == check[1]
        attributes.unlink()
        if found:
            return True
    return False


def archive_digest(repo, ref, algorithm, extra=()):
    digest = hashlib.new(algorithm)
    with subprocess.Popen(["git", "-C", str(repo), "-c", "core.abbrev=no", "archive", *extra,
                           "--format", "tar", ref], stdout=subprocess.PIPE) as process:
        for block in iter(lambda: process.stdout.read(1 << 20), b""):
            digest.update(block)
    if process.returncode:
        raise SourceError(f"git archive {ref} failed")
    return digest.hexdigest()


def fetch_git(url, fragment, repo, full=False):
    """A bare repository with the commit of `tag=` or `commit=`; the ref."""
    kind, _, value = fragment.partition("=")
    if kind not in ("tag", "commit") or not value or value.startswith("-"):
        raise SourceError(f"{url}#{fragment}: neither a tag nor a commit")
    shutil.rmtree(repo, ignore_errors=True)
    repo.mkdir(parents=True)
    git(repo, "init", "-q", "--bare")
    depth = [] if full else ["--depth=1"]
    ref = f"refs/tags/{value}" if kind == "tag" else value
    if full:
        spec = ["+refs/heads/*:refs/heads/*", "+refs/tags/*:refs/tags/*"]
    else:
        spec = [f"{ref}:{ref}" if kind == "tag" else value]
    try:
        retry(lambda: git(repo, "fetch", "-q", "--no-tags", *depth, url, *spec), 3)
        git(repo, "rev-parse", "--verify", f"{ref}^{{commit}}")
    except (SourceError, subprocess.CalledProcessError) as error:
        if full:
            raise SourceError(f"{url}#{fragment}: cannot be fetched: {error}") from None
        return fetch_git(url, fragment, repo, full=True)  # a server without fetch by commit
    return value


def repository_name(url):
    return url.rstrip("/").rsplit("/", 1)[-1].removesuffix(".git").lower()


def submodule_commit(url, repos):
    """An unpinned git source is a submodule: its commit in a pinned one."""
    for repo, ref in repos:
        try:
            text = git(repo, "show", f"{ref}:.gitmodules")
        except subprocess.CalledProcessError:
            continue
        for block in re.split(r"^\[submodule ", text, flags=re.M)[1:]:
            values = dict(re.findall(r"^\s*(\w+)\s*=\s*(\S+)", block, re.M))
            if repository_name(values.get("url", "")) == repository_name(url):
                entry = git(repo, "ls-tree", ref, "--", values["path"]).split()
                if len(entry) > 2 and entry[1] == "commit":
                    return entry[2]
    return None


def cargo_locks(repos, files):
    """The top-level Cargo.lock texts of the sources (not of vendored ones)."""
    for repo, ref in repos:
        names = git(repo, "ls-tree", "-r", "--name-only", ref).splitlines()
        if any("/vendor/" in f"/{n}" and n.endswith("Cargo.toml") for n in names):
            continue
        for name in names:
            if name.endswith("Cargo.lock") and name.count("/") <= 1:
                yield git(repo, "show", f"{ref}:{name}")
    for path in files:
        if not re.search(r"\.(tar(\.\w+)?|tgz|crate)$", path.name):
            continue
        try:
            with tarfile.open(path) as tar:
                found, vendored = [], False
                for member in tar:
                    vendored |= "/vendor/" in member.name and member.name.endswith("Cargo.toml")
                    if member.isfile() and member.name.endswith("/Cargo.lock") \
                            and member.name.count("/") <= 2:
                        found.append(tar.extractfile(member).read().decode())
        except tarfile.TarError:
            continue
        if not vendored:
            yield from found


def crates(locks, dest):
    """Download what the Cargo.lock files name; {file: sha256}, [git sources]."""
    wanted, other = {}, set()
    for text in locks:
        for package in tomllib.loads(text).get("package", []):
            source = package.get("source")
            if source == CRATES:
                wanted[f"{package['name']}-{package['version']}.crate"] = \
                    (package["name"], package["checksum"])
            elif source:
                other.add(source)
    if wanted:
        dest.mkdir()
    for file, (name, checksum) in sorted(wanted.items()):
        download(f"https://static.crates.io/crates/{name}/{file}", dest / file)
        if digest_of(dest / file, "sha256") != checksum:
            raise SourceError(f"{file}: differs from Cargo.lock")
    return {f: c for f, (_, c) in sorted(wanted.items())}, sorted(other)


def zstd_archive(repo, ref, prefix, dest):
    with open(dest, "wb") as out:
        # Every file of the commit: without the tree's export-ignore.
        producer = subprocess.Popen(["git", "-C", str(repo), "archive",
                                     "--worktree-attributes", "--format", "tar",
                                     f"--prefix={prefix}/", ref], stdout=subprocess.PIPE)
        subprocess.run(["zstd", "-q", "-12", "-T0", "--long=27"], stdin=producer.stdout,
                       stdout=out, check=True)
        producer.stdout.close()
        if producer.wait():
            raise SourceError(f"git archive {ref} failed")


def git_source(url, fragment, sums, index, parts, work, repos, label):
    """Export one git source; the record of it."""
    count = len(repos)
    if not fragment:
        commit = submodule_commit(url, repos)
        if commit is None:
            return {"url": url, "omitted": "no tag or commit in the recipe and no submodule of a "
                                           "source: not part of what was built"}
        fragment, check = f"commit={commit}", None
    else:
        check = expected(sums, index)
    repo = work / f"git{count}"
    listed, url = url, moved(url)
    if re.fullmatch(r"tag=[0-9a-f]{40}", fragment):
        fragment = fragment.replace("tag=", "commit=")  # jack2
    ref = fetch_git(url, fragment, repo)
    if check and not is_archive(repo, ref, check):
        # export-subst (git describe) needs the history.
        ref = fetch_git(url, fragment, repo, full=True)
        if not is_archive(repo, ref, check):
            raise SourceError(f"{url}#{fragment}: differs from the recipe's {check[0]}")
    repos.append((repo, ref))
    name = f"{label or repository_name(url)}.tar.zst"
    if (parts / name).exists():
        name = f"{count}-{name}"
    zstd_archive(repo, ref, name.removesuffix(".tar.zst"), parts / name)
    return {"url": listed, "from": url, "file": name, fragment.split("=")[0]: ref,
            "commit": git(repo, "rev-parse", f"{ref}^{{commit}}").strip(),
            "checked": check[0] if check else "submodule commit"}


def recompressed(path):
    """GitLab may answer a .tar.bz2 with gzip: make it bzip2 again."""
    if path.suffix != ".bz2" or path.read_bytes()[:2] != b"\x1f\x8b":
        return False
    path.write_bytes(bz2.compress(gzip.decompress(path.read_bytes()), 9))
    return True


def collect_arch(package, out, work):
    """Arch's own source package (makepkg --allsource) of this version."""
    name = f"{package['base']}-{package['version']}.src.tar.gz"
    work.mkdir(parents=True)
    download(f"{ARCH_SOURCES}/{urllib.parse.quote(name)}", work / name)
    with tarfile.open(work / name) as tar:
        if f"{package['base']}/PKGBUILD" not in tar.getnames():
            raise SourceError(f"{name}: no PKGBUILD")
    out.mkdir(parents=True, exist_ok=True)
    base = asset_name(package).removesuffix(".src.tar")
    record = {"schema": "skadi.source/1", **package,
              "sources": [{"url": f"{ARCH_SOURCES}/{name}", "file": name, "checked": "https only",
                           "sha256": digest_of(work / name, "sha256")}]}
    (work / "SOURCE.json").write_text(json.dumps(record, indent=1, sort_keys=True) + "\n")
    with tarfile.open(out / asset_name(package), "w", format=tarfile.PAX_FORMAT) as tar:
        for file in ("SOURCE.json", name):
            tar.add(work / file, f"{base}/{file}")


def collect(package, recipes, out, work):
    """The source archive of one package base; its files in `out`."""
    parts = work / "parts"
    parts.mkdir(parents=True)
    shutil.copyfile(recipes / recipe_name(package), parts / "recipe.tar")
    if digest_of(parts / "recipe.tar", "sha256") != package["recipe_sha256"]:
        raise SourceError("the recipe differs from the list")
    with tarfile.open(parts / "recipe.tar") as tar:
        local = {n.removeprefix("recipe/") for n in tar.getnames()}
        text = tar.extractfile("recipe/.SRCINFO").read().decode()
    sources, sums = srcinfo(text)
    repos, records = [], []
    entries = [(i, *split(s)) for i, s in enumerate(sources)]
    # Pinned git sources first: they name the commits of the others.
    for i, name, url, fragment in sorted(entries, key=lambda e: not e[3]):
        scheme = url.split("://", 1)[0] if "://" in url else ""
        if not scheme:
            if url not in local:
                raise SourceError(f"{url}: not in the recipe")
        elif scheme.startswith("git"):
            records.append(git_source(url.removeprefix("git+"), fragment, sums, i, parts, work,
                                      repos, name))
        elif scheme.startswith("hg"):
            kind, _, ref = fragment.partition("=")
            if url != NSS or not re.fullmatch(r"NSS(_[0-9]+)+_RTM", ref):
                raise SourceError(f"{url}: Mercurial")
            file = f"nss-{ref[4:-4].replace('_', '.')}.tar.gz"
            url = f"https://ftp.mozilla.org/pub/security/nss/releases/{ref}/src/{file}"
            download(url, parts / file)
            records.append({"url": url, "file": file, kind: ref, "checked": "https only",
                            "sha256": digest_of(parts / file, "sha256")})
        elif scheme in ("https", "http", "ftp"):
            file = name or url.split("?")[0].rstrip("/").rsplit("/", 1)[-1]
            check = expected(sums, i)
            if check is None and SIGNATURE.search(url):
                continue  # a signature of a file whose checksum the recipe has
            if check is None:
                raise SourceError(f"{url}: no checksum")
            if "/" in file or (parts / file).exists():
                raise SourceError(f"{file}: name")
            origin = MOVED_UNCHECKED.get(url, moved(url))
            download(origin, parts / file)
            if url in MOVED_UNCHECKED:
                check = ("tag at the project's new home",)
            elif digest_of(parts / file, check[0]) != check[1] and not (
                    recompressed(parts / file) and digest_of(parts / file, check[0]) == check[1]):
                raise SourceError(f"{url}: differs from the recipe's {check[0]}")
            records.append({"url": url, "from": origin, "file": file, "checked": check[0],
                            "sha256": digest_of(parts / file, "sha256")})
        else:
            raise SourceError(f"{url}: scheme")
    found, other = crates(cargo_locks(repos, sorted(parts.iterdir())), parts / "crates")
    record = {"schema": "skadi.source/1", **package, "sources": records, "crates": found}
    if other:
        record["crates_from_git"] = other
        for n, source in enumerate(other):
            # git+https://host/repo?tag=x#commit
            url, _, commit = source.removeprefix("git+").partition("#")
            repo = work / f"crate-git{n}"
            ref = fetch_git(url.split("?")[0], f"commit={commit}", repo)
            zstd_archive(repo, ref, f"crate-{repository_name(url.split('?')[0])}",
                         parts / f"crate-{n}-{repository_name(url.split('?')[0])}.tar.zst")
    (parts / "SOURCE.json").write_text(json.dumps(record, indent=1, sort_keys=True) + "\n")
    out.mkdir(parents=True, exist_ok=True)
    target = out / asset_name(package)
    base = target.name.removesuffix(".src.tar")

    def plain(info):
        info.uid = info.gid = info.mtime = 0
        info.uname = info.gname = ""
        info.mode = 0o755 if info.isdir() else 0o644
        return info
    with tarfile.open(target, "w", format=tarfile.PAX_FORMAT) as tar:
        for path in sorted(parts.rglob("*")):
            tar.add(path, f"{base}/{path.relative_to(parts)}", recursive=False, filter=plain)
    if target.stat().st_size > PART:
        subprocess.run(["split", f"--bytes={PART}", "--numeric-suffixes=1",
                        "--suffix-length=1", str(target), f"{target}.part"], check=True)
        target.unlink()


def public_assets(release):
    """Names of the release's archives, read without a token (empty outside
    a runner): a rerun collects only what is missing."""
    repo, names = os.environ.get("GITHUB_REPOSITORY"), set()
    if not repo:
        return names
    page = 1
    base = f"https://api.github.com/repos/{repo}/releases"
    with urllib.request.urlopen(f"{base}/tags/{release}", timeout=60) as response:
        number = json.load(response)["id"]
    while True:
        with urllib.request.urlopen(f"{base}/{number}/assets?per_page=100&page={page}",
                                    timeout=60) as response:
            found = json.load(response)
        names |= {a["name"] for a in found}
        if len(found) < 100:
            return names
        page += 1


def cmd_collect(doc, args):
    index, count = map(int, args.shard.split("/"))
    failed = []
    try:
        present = public_assets(doc["release"])
    except OSError as error:  # the anonymous rate limit: collect everything
        print(f"SOURCES_NOTE the release cannot be read: {error}")
        present = set()
    for package in doc["bases"][index::count]:
        if {asset_name(package), asset_name(package) + ".part1"} & present:
            continue
        if args.only and package["base"] not in args.only:
            continue
        work = args.dir / "work"
        shutil.rmtree(work, ignore_errors=True)
        errors = (SourceError, OSError, subprocess.CalledProcessError, ValueError, KeyError)
        try:
            collect(package, args.list.parent / "recipes", args.dir / "out", work)
            print(f"SOURCE_OK {asset_name(package)}", flush=True)
        except errors as error:
            try:
                shutil.rmtree(work, ignore_errors=True)
                collect_arch(package, args.dir / "out", work)
                print(f"SOURCE_OK {asset_name(package)} (Arch's source package: {error})",
                      flush=True)
            except errors:
                failed.append(package["base"])
                print(f"SOURCE_FAIL {package['base']} {package['version']}: {error}", flush=True)
    shutil.rmtree(args.dir / "work", ignore_errors=True)
    if failed:
        (args.dir / "failed.txt").write_text("\n".join(failed) + "\n")
    print(f"SOURCES_COLLECTED failed={failed}")
    return 0  # what was collected is uploaded; `index` refuses an incomplete release


def gh(*args, **options):
    return subprocess.run(["gh", *args], check=True, text=True, stdout=subprocess.PIPE,
                          **options).stdout


def published(release):
    repo = os.environ["GITHUB_REPOSITORY"]
    found = json.loads(gh("api", f"repos/{repo}/releases/tags/{release}"))
    pages = json.loads(gh("api", "--paginate", "--slurp",
                          f"repos/{repo}/releases/{found['id']}/assets?per_page=100"))
    return {a["name"]: a for page in pages for a in page}


def cmd_upload(doc, args):
    """An archive already in the release stays: sources are upstream's and
    checked, but `git archive | zstd` of another run may differ in bytes."""
    existing = published(doc["release"])
    out = args.dir / "out"
    for path in sorted(out.iterdir()) if out.is_dir() else ():
        if path.name not in existing:
            retry(lambda: gh("release", "upload", doc["release"], str(path), "--clobber", "-R",
                             os.environ["GITHUB_REPOSITORY"]))
            print(f"SOURCE_UPLOADED {path.name} size={path.stat().st_size}", flush=True)
    return 0


def index_document(doc, existing):
    """SOURCES.json; raises on a base without its archive."""
    archives, missing = {}, []
    for package in doc["bases"]:
        name = asset_name(package)
        files = sorted(n for n in existing if n == name or re.fullmatch(
            re.escape(name) + r"\.part[1-9]", n))
        if not files or (files[0] != name and [f[-1] for f in files]
                         != [str(i + 1) for i in range(len(files))]):
            missing.append(package["base"])
        archives[f"{package['base']} {package['version']}"] = [
            {"file": f, "size": existing[f]["size"],
             "sha256": (existing[f].get("digest") or "").removeprefix("sha256:")} for f in files]
    if missing:
        raise SystemExit(f"SOURCES_FAIL not in the release ({len(missing)}): {missing}")
    result = {k: v for k, v in doc.items() if k != "bases"}
    result.update(schema="skadi.sources/2", archives=archives)
    return result


def cmd_index(doc, args):
    result = index_document(doc, published(doc["release"]))
    args.dir.mkdir(parents=True, exist_ok=True)
    path = args.dir / "SOURCES.json"
    path.write_text(json.dumps(result, indent=1, sort_keys=True) + "\n")
    gh("release", "upload", doc["release"], str(path), "--clobber", "-R",
       os.environ["GITHUB_REPOSITORY"])
    print(f"SOURCES_OK archives={len(result['archives'])} packages={len(doc['packages'])}")
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("command", choices=("matrix", "collect", "upload", "index"))
    parser.add_argument("list", type=Path)
    parser.add_argument("dir", type=Path, nargs="?")
    parser.add_argument("--shard", default="0/1")
    parser.add_argument("--only", nargs="*")
    parser.add_argument("--github-output", type=Path)
    args = parser.parse_args()
    doc = load(args.list)
    if args.command == "matrix":
        with open(args.github_output, "a") as out:
            out.write("matrix=" + json.dumps(
                {"shard": [f"{i}/{SHARDS}" for i in range(SHARDS)]}) + "\n")
        return 0
    return {"collect": cmd_collect, "upload": cmd_upload, "index": cmd_index}[args.command](
        doc, args)


if __name__ == "__main__":
    sys.exit(main())
