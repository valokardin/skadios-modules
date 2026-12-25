# skadios-modules

SkadiOS module build and distribution infrastructure.

SkadiOS is an immutable, modular Linux system. It is assembled from
independently versioned, read-only EROFS **modules**, each mounted only
through dm-verity with a signed root hash. Every third-party component
comes from official, signed Arch Linux binary packages, pinned by a lock
file to one archive snapshot. Nothing is compiled from third-party
sources, and there is no AUR and no custom package repository.

This repository builds **candidates** of those modules in GitHub Actions.
A candidate is never trusted because CI built it. It becomes a release only
after an independent rebuild elsewhere produces the same bytes, verification
passes there, and the owner signs offline (see [Trust model](#trust-model)).

## Module sets

| Set | Modules | Contents |
|---|---|---|
| `minimal` | `base`, `runtime`, kernel | the bootable core: glibc, systemd, the C++ runtime, the Arch kernel and its module image |
| `graphics` | `minimal` + `graphics`, `graphics.mesa`, `weston-test` | Graphics.Common (Wayland, DRM, fonts), Mesa with libglvnd as a submodule; `weston-test` is a test module, never in a product set |
| `gaming` | `graphics` + `gaming` | the Steam gaming session (gamescope, 32-bit libraries) |

A module depends on another only through an audited capability edge.
Every setuid, setgid or file-capability bit needs a recorded decision. Each
set passes an ELF audit before it is built: SONAMEs, versioned symbols,
`DT_NEEDED`, RPATH and file ownership.

## How a candidate is built

```
plan:       ci/sdk.json ──► Build SDK (SHA-256 pinned) ──► ci/matrix.py
                                    (module registry of the SDK's set locks)
build × N:  one runner per job ──► module-builder root ──► skadi_module.py build
            ──► verify ──► digests ──► ci/parts.py fragment ──► part artifact
aggregate:  all parts ──► ci/parts.py aggregate ──► candidates.json (digests)
```

1. **Plan.** `ci/fetch-sdk.py` downloads the archive named in `ci/sdk.json`
   and refuses any archive whose SHA-256 differs from the pin; the SDK's own
   `skadi_module.py unpack` checks every file against `SDK-MANIFEST.json`.
   `ci/matrix.py` reads the module registry from the SDK: the `module` of
   every package in each set lock. Nothing is listed in the workflow.
2. **Matrix.** One GitHub-hosted runner per job, `fail-fast: false`,
   `max-parallel` (input, default 6):
   - one job per module (`minimal:base`, `graphics:graphics.mesa`,
     `gaming:kernel`, …): the module is composed with the modules it
     requires (`compose --modules`), exactly as in the whole set, and only
     its own digests are kept;
   - one job per set (`minimal:*`, …): the whole set composed, with the
     unchanged ELF audit and compatibility checks of the set.
3. **Build environment** (every job). The SDK pins an `archlinux-bootstrap`
   image by SHA-256, from the same month as the package snapshot. Inside
   it, the *module-builder* lock installs every tool that shapes output
   bytes: erofs-utils, cryptsetup, kmod, zstd, python, the Rust toolchain.
   Everything runs rootless, in user namespaces with subordinate IDs;
   `ci/runner-check.py` records first that the runner provides them.
   Every job uses the same SDK, snapshot locks and module-builder lock.
4. **Build, PRE check, part.** `skadi_module.py build` installs the locked
   packages, inventories them, composes the EROFS images, computes their
   dm-verity trees and writes **unsigned** descriptor bodies;
   `skadi_module.py verify` recomputes every digest and root hash;
   `skadi_module.py digests` and `ci/parts.py fragment` keep only digests.
   `ci/measure.py` records free space before the build, peak disk use,
   package cache size, the size of what was built and the duration.
5. **Aggregate.** `ci/parts.py aggregate` checks that every expected part
   exists exactly once, that all parts come from one SDK, one source commit,
   one module-builder and the SDK's set locks, and that every module built
   by its own job equals the same module of its set's whole composition,
   field by field and descriptor body byte for byte. It then writes the
   canonical `candidates.json`. A selective build (`modules` input) writes
   `PARTIAL.json` and no `candidates.json`: it is never a release candidate.

A runner gives away digests, unsigned descriptor bodies, runner evidence and
the image of a module listed in `ci/publish.json`, whose licences the owner
admitted for redistribution. Nothing else leaves it.

The workflows:

- `.github/workflows/build.yml` runs on push to `main` or a `ci/*` branch,
  weekly, and manually (`workflow_dispatch`, available only once the
  workflow is on the default branch; the inputs select modules and the
  parallelism). Its permissions are `contents: read`; it uses no secrets
  and no caches.
- `.github/workflows/publish.yml` runs when the owner pushes
  `release/assets.json` to the branch `release`. It copies the listed files
  from one build run to the release after checking their SHA-256. It is the
  only job with `contents: write`, runs in the environment `release` and
  holds no signing key.
- `.github/workflows/pr.yml` runs on pull requests and does nothing but
  `ci/lint.py`.

Third-party actions are pinned to commits:
- `actions/checkout` v7.0.1;
- `actions/upload-artifact` v7.0.2;
- `actions/download-artifact` v7.0.0.

`ci/lint.py` rejects workflows that break these rules:
- an action not pinned to a commit, or not on the allowlist;
- `pull_request_target`, self-hosted runners;
- widened permissions (except the exact publish job);
- secrets, or tokens left in the checkout;
- expressions expanded into a shell;
- uploads other than digests, runner evidence and admitted images, downloads other than
  parts and evidence;
- a matrix not taken from the plan job, without `fail-fast: false` or
  without `max-parallel`.

## Trust model

CI is an **untrusted builder**. It holds no signing key of any kind and no
secrets. It can upload files to a release, but SkadiOS accepts a file only if
the TUF metadata, signed by the owner offline, names its length and SHA-256.

A digest is admitted to signing only after all of these hold:

- the owner forms the same SDK from the private SkadiOS tree, and its
  SHA-256 equals the one CI used;
- an independent local build from that SDK produces byte-identical
  candidates;
- the verification suite (SVE) passes on that result;
- the licence review of every package in the module is complete.

The offline signer works on its own byte-identical build, never on CI
artifacts. Successful CI builds are not release approvals.

Files: release `targets-1`, named by SHA-256 and never replaced. Metadata:
GitHub Pages (`metadata/`).

## Licensing

- This repository: MIT (`LICENSE`, Copyright (c) 2026 ValoKarDin).
- The Build SDK carries its own licence notices in `LICENSES/`:
  - SkadiOS's own material (its build tools and the SkadiOS code of its
    binaries): MIT, Copyright (c) 2026 ValoKarDin, scope stated in
    `LICENSES/LICENSE`;
  - Rust crates linked into its binaries, each with its licence files;
  - the Rust standard library;
  - musl libc, linked into the static boot binaries.
- Module contents keep the licences of their Arch packages. A module is
  published only after every package licence in it has been reviewed.
  The corresponding source of every GPL-family package (recipe, patches,
  upstream sources) is in the release `sources-N`; its `SOURCES.json` lists
  all packages, licences and archives.
- Steam and other components without redistribution rights are built for
  verification but never published.

## Repository layout

```
.github/workflows/build.yml   candidate builds (Z1/Z2)
.github/workflows/publish.yml upload of the images the owner signed
.github/workflows/sources.yml corresponding source, from upstream
.github/workflows/pr.yml      pull-request lint (Z0)
ci/sdk.json                   Build SDK pin: version, URL, SHA-256
ci/fetch-sdk.py               download and verify the SDK
ci/runner-check.py            evidence of the runner's isolation primitives
ci/matrix.py                  build matrix from the SDK's module registry
ci/measure.py                 resources of one job; summary of all jobs
ci/parts.py                   per-job digests part; aggregation into candidates
ci/image.py                   image of an admitted module for publication
ci/publish.json               modules admitted for publication
ci/publish.py                 upload of the files the owner signed
ci/sources.py                 corresponding source of the published modules
ci/lint.py                    workflow policy checks
```

## Status

The infrastructure is in its first deployment, and no release has been
made.
