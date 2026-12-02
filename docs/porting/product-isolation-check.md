# Product isolation check

The [porting guide](README.md) rule: a change for one product (target) leaves
every other product's image byte-identical, apart from build metadata.
`build/ci/compare-target-images.py` checks it on two build outputs. It is not
wired into CI yet; the workflow change is proposed below.

## Design

**Scope.** The pull request body names the targets it may change, like the
`Release impact:` line: `Targets: lidar`, `Targets: radar_puffin, biscuit`, or
`Targets: all` for a shared change. No line, or `Targets: none`, means no
target may change. Names are checked against `release/targets/*.json`. Unlike
labels, the line is reviewed text and needs no setup in each repository.

**What is compared.** For every target outside the scope:

- the boot image: Android header, MTK `KERNEL` wrapper, zImage, appended
  DTB, and every initramfs member (name, mode, owner, links, mtime, device,
  content);
- each feature payload: every file record in its manifest (path, mode, size,
  SHA-256) and the payload digest, checked against the payload when present.

Records that only describe these files are not compared: the OTA bundle
(`boot.img` plus a signed version manifest), `SHA256SUMS`, `build.json`,
`provenance.txt`, feature plans, the installer.

**Metadata.** Only these values are masked, and only in members that differ:

1. Boot header sizes and SHA-1 id, MTK wrapper size: derived from payloads.
2. Kernel: the `KBUILD_BUILD_TIMESTAMP` string (build.sh takes it from the
   Linux commit time), the built-in initramfs mtimes equal to it, the GNU
   build id, and the decompressor's known address slots, each only when it
   moved by exactly the shift of the symbol it names: `_magic_end` (header
   0x2c), the `.table` piggy-size entry, the `LC0` and `LC1` words
   (`__bss_start`, `_end`, `_got_start`, `_got_end`, stack end, `_edata`,
   headroom, inflated-size offset), `-fpic` GOT-reference literals (checked
   against their `ldr`/`add rX, pc, rX` pair) and the GOT entries. Any other
   decompressor word that changes is a difference. A Thumb-2 decompressor or
   an unknown layout is compared byte for byte.
3. `ui-manifest.txt`: `source_commit`, `source_diff_sha256`, `source_digest`;
   `file=` digests of files that ship as members and are compared directly.
4. In any member: the exact Product, Platform, Linux and UI commits, the UI
   source digest, the whole `X.Y.Z` version, and then the ELF build id.
   LibreEcho-UI compiles all of these into `libreecho-web`.

Anything else that differs is reported by member.

**Baseline.** The base branch's last artifact is cheap but rarely matches: component tips move, push builds package only radar_puffin,
and sandbox artifacts expire after 3 days. Rebuilding the base in the same
run is exact but doubles the build. Proposed: every build saves an
identity record (each target's `boot.img`, feature manifests and source
records, about 16 MiB per target) in the Actions cache, keyed by source set.
A pull request restores the record for its base source set and rebuilds the
base, in parallel with the head build, only on a miss.

**Other repositories.** A UI, Platform or Linux pull request is checked by a
Product build that uses the pull request's head for that component and the
base branch tips for the rest; its baseline is the same build with the
component's base tip.

## Proposed workflow change (not made)

1. `build-release.yml`, pull requests: build every registered target; record
   `ui_source_digest=` and `version=` in `release-source-commits.txt`; save the
   identity record; add a `baseline-image` job (cache, or base rebuild on miss).
2. New `product-isolation.yml` on `workflow_run` (build completed) and
   `pull_request: edited`: run the tool on both records, upload the JSON,
   report one check.
3. `workflow_dispatch` inputs for a component pull request, dispatched from
   that repository's CI, posting a status back.
4. Add `build.tests.test_compare_target_images` to the contract checks.

## Running it

```sh
build/ci/compare-target-images.py BASE_DIR HEAD_DIR --pr-body body.md --json result.json
```

Exit status 0 passes, 1 reports a target outside the scope that changed, 2
means the inputs could not be compared. `--base-meta`/`--head-meta
LABEL=VALUE` add metadata values a build does not record yet, such as
`ui-source-digest`. LABEL is one of `product`, `platform`, `linux`, `ui` (a
40-hex commit), `ui-source-digest` (64 hex) or `version` (`X.Y.Z`); any other
label or value shape is an input error.
