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
ci/sdk.json ──► Build SDK (SHA-256 pinned) ──► module-builder root
                                                (pinned archlinux-bootstrap
                                                 + module-builder lock)
           ──► skadi_module.py build ──► verify ──► digests ──► artifact
```

1. **Build SDK.** `ci/fetch-sdk.py` downloads the archive named in
   `ci/sdk.json`. It refuses any archive whose SHA-256 differs from the pin.
   The SDK's own `skadi_module.py unpack` then checks every file against
   `SDK-MANIFEST.json`.
2. **Build environment.** The SDK pins an `archlinux-bootstrap` image by
   SHA-256, from the same month as the package snapshot. Inside it, the
   *module-builder* lock installs every tool that shapes output bytes:
   erofs-utils, cryptsetup, kmod, zstd, python and the Rust toolchain.
   Everything runs rootless, in user namespaces with subordinate IDs.
   `ci/runner-check.py` records first that the runner provides them.
3. **Build.** `skadi_module.py build --sets minimal,graphics,gaming`
   performs these steps for every module:
   - install the locked packages;
   - inventory them;
   - compose the EROFS image;
   - compute its dm-verity tree;
   - write an **unsigned** descriptor body.
4. **PRE check.** `skadi_module.py verify` recomputes every digest and root
   hash with the builder's tools.
5. **Artifact.** `skadi_module.py digests` keeps only `candidates.json` and
   the unsigned descriptor bodies. **No module content leaves the runner**:
   no images, kernel or boot images. `ci/lint.py` enforces this.

The workflows:

- `.github/workflows/build.yml` runs on push to `main` or a `ci/*` branch,
  manually, and
  weekly. Its permissions are `contents: read`; it uses no secrets and no
  caches.
- `.github/workflows/pr.yml` runs on pull requests and does nothing but
  `ci/lint.py`.

Third-party actions are pinned to commits:
- `actions/checkout` v7.0.1;
- `actions/upload-artifact` v7.0.2.

`ci/lint.py` rejects workflows that break these rules:
- an action not pinned to a commit, or not on the allowlist;
- `pull_request_target`;
- widened permissions;
- secrets, or tokens left in the checkout;
- expressions expanded into a shell;
- uploads other than the digests and the runner evidence.

## Trust model

CI is an **untrusted builder**. It holds no signing key of any kind and no
secrets. It cannot publish a release or sign an update.

A digest is admitted to signing only after all of these hold:

- the owner forms the same SDK from the private SkadiOS tree, and its
  SHA-256 equals the one CI used;
- an independent local build from that SDK produces byte-identical
  candidates;
- the verification suite (SVE) passes on that result;
- the licence review of every package in the module is complete.

The offline signer receives a list of digests, never CI artifacts.
Successful CI builds are not release approvals.

Releases are distributed through immutable GitHub Releases and TUF
metadata. None exist yet.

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
  GPL-family sources are published next to the release that contains the
  binaries.
- Steam and other components without redistribution rights are built for
  verification but never published.

## Repository layout

```
.github/workflows/build.yml   candidate builds (Z1/Z2)
.github/workflows/pr.yml      pull-request lint (Z0)
ci/sdk.json                   Build SDK pin: version, URL, SHA-256
ci/fetch-sdk.py               download and verify the SDK
ci/runner-check.py            evidence of the runner's isolation primitives
ci/lint.py                    workflow policy checks
```

## Status

The infrastructure is in its first deployment, and no release has been
made.
