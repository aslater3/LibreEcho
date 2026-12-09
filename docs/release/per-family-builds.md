# Per-family build and publish pipelines (design)

Status: **design; the owner's decisions of 2026-12-01 are recorded in section 8
(tag rename in section 9). Nothing in this document is implemented.** It covers #394 (Echo Plus 2nd Gen / Lidar adoption), applies the
product-isolation rule in #405, and reviews #414 (arm64 in the same build job).

Owner direction, 2026-12-01: *break out the CI runs so we get individual boot
images, one combined for radar/biscuit and one for lidar, so when the final
build and publish jobs run, lidar gets its own set of packages.*

The hard requirement behind that direction:

> A Lidar failure must never block or alter radar_puffin/biscuit builds or
> publishing.

Everything below was read on `release/0.15.0` at `98b535a` (Product),
`5a3ad21` (Platform), Installer-Web `main`, and #414 at `1d3d0fe`. File
references are to those heads.

## 1. Today, in one page

**Build** (`.github/workflows/build-release.yml`, one run, four jobs):

| Job | Role | Target-aware? |
|---|---|---|
| `resolve-and-preflight` | Resolves the four component SHAs, purpose (`sandbox`/`dev`/`prd`), channel, signing mode and release tag (`radar-puffin-{build,nightly}-…` or `radar-puffin-vX.Y.Z`). | No: the tag is product-wide. |
| `contract-checks` | Host unit suites, Python and shell syntax. | No. |
| `prepare-public-inputs` | Public input inventory, musl toolchain, ARMHF cross root, neural deps, mDNS packages. Cached in layers, then uploaded as artifacts keyed by `source_set_id`. | No: armhf userspace only. |
| `build-image` | Kernel (cache `libreecho-kernel-out-v2-parity-radar_puffin-biscuit-…`), userspace, UI, features, a boot image per target, OTA signing, completeness gate. Uploads one artifact `libreecho-<ref>-<sha7>`. | Yes, through `build/build.sh --targets`. |

`build/build.sh` validates the target list (`validate-targets.py`), takes the
**first** target's descriptor for the kernel (`TARGET="${selected_targets[0]}"`,
line 401), compiles one kernel and one userspace, then calls
`package_target_image` once per target (lines 2296-2856). Each target gets its
own run root, boot image, OTA candidate and `CURRENT.candidate`.

Environment selection in `build-image`: `dev-build` for unsigned sandbox,
otherwise `dev-release` or `stable-release` (these hold
`LIBREECHO_OTA_SIGNING_KEY_HEX` and need owner approval).

Triggers: `push` and `pull_request` to `main`/`release/**` (sandbox, targets
default to `radar_puffin`), `schedule` nightly 03:17 UTC (sandbox,
`radar_puffin` only, never published), `workflow_dispatch` (`targets`,
`build_purpose`, `sandbox_signing`, `release_version`, `validated_dev_build`).

**Publish** (`.github/workflows/publish-release.yml`, `workflow_run`, so it
always runs the copy on **`main`** while the scripts come from the built commit):

- `route-publication` runs only when the build run's **overall conclusion is
  `success`** and the event was a dispatch. `release_route.py` maps the
  `release-request.json` to `none`/`dev`/`stable`.
- `publish-hosted-dev` (environment `public-release`): `prepare-dev-release.py`,
  which for more than one target calls `combined_release.prepare_if_combined`;
  then `prepare-twrp-installs.py`; then one prerelease with the whole asset set.
  It requires the asset set to match exactly (`ALREADY_PUBLISHED` otherwise).
- `publish-stable` (environment `public-release`, no reviewer):
  `generate-release-notes.py`, `prepare-stable-release.py`,
  `publish-stable-release.sh`, which deletes and re-uploads all draft assets and
  then sets `make_latest=true`.
- `advance-v3-pointer` (manual, environment `ota-signing`):
  `publish_dev_pointer.py` writes `release-pointer-v3.txt` on the mutable
  `<slug>-dev-channel` release.

**Asset naming** (`target_registry.asset_prefix`): Radar keeps
`libreecho-<tag>-*`; every other target gets `libreecho-<slug>-<tag minus
radar-puffin->-*`. The 0.14.6 release has 76 assets: per target `boot.img`,
`.ota.tar`, five feature squashfs + manifests, `build.json`, `feature-plan.json`,
`feature-assets.json`, `initial-install.tar`, `installer.py`, `run-one-shot.sh`,
`ota-public-key.hex`, `release-notes.md`, `SHA256SUMS`, content-addressed
`libreecho-<slug>-base-<feature>-<sha>.*` payloads, `release-completeness.json`,
`<slug>-install.zip`/`-bundle.manifest`/`TWRPINSTALL-SHA256SUMS`, the stable
alias `libreecho-<slug>-stable.ota.tar`, and one product-wide
`libreecho-<tag>-targets.json` (`libreecho-combined-release-v1`).

**Consumers:**

| Consumer | How it finds its assets |
|---|---|
| Device updater (Platform `initramfs/libreecho-update-fetch`) | Stable: `$BASE/latest/download/libreecho-<slug>-stable.ota.tar` (line 299), base `dl.libreecho.org` or `github.com/aslater3/LibreEcho/releases`. Dev: pointer `download/<slug>-dev-channel/release-pointer-v3.txt`, tag must match `^radar-puffin-(build\|nightly)-…$` (line 347), OTA `download/<tag>/libreecho-<slug>-<tag minus radar-puffin->.ota.tar` (line 321). Slugs are a hard `case radar_puffin\|biscuit` (line 331; also `libreecho-update:119-123`, `libreecho-target-manifest:21-25`). Feature payloads: `libreecho-generation:394` fetches `download/<signed manifest release>/<asset>`. |
| `dl.libreecho.org` Worker (Installer-Web `mirror/worker/src/worker.js`) | `POINTER_TAG=/^(radar-puffin\|biscuit)-dev-channel$/` (25), `TAG=/^radar-puffin-(v…\|nightly-…\|build-…)$/` (27), proxies `latest/download` uncached (120-122), serves pinned tags from R2 then GitHub. |
| Browser installer (Installer-Web `js/`) | Lists `releases?per_page=30` (`release.js:101`); tag regex `release.js:52`, unmatched tags become "development"; boards from `libreecho-<tag>-targets.json` and `<slug>-TWRPINSTALL-SHA256SUMS` (`targets.js:62-80`); a release without `targets.json` is offered to Radar only; profiles in `profiles.js`. |
| CLI installer (`tools/libreecho-install.py`, `run-one-shot.sh`) | Tag regex `install.py:33`, enforced in three places; prefix derivation 958-962; `run-one-shot.sh latest` resolves `releases/latest` and requires `<prefix>-initial-install.tar`. |
| GH fallback mirror `LibreEcho/LibreEcho` | Stable releases copied by hand and marked latest; still on the `libreecho-generation` allowlist. |
| `libreecho-stats` | Opt-in ping counter; `HW=Set(["radar","biscuit"])`, bare SemVer versions. Does not read tags. |
| Tag ruleset `release-tags` | Protects `refs/tags/v*` and `refs/tags/radar-puffin-v*`. |

The key fact for publishing: **every field device finds its stable OTA through
the repository-wide `releases/latest`.** Only one release can be latest.

## 2. Build families

### 2.1 Definition

A **build family** is the set of targets that share one kernel build (one
architecture, one defconfig, one kernel cross toolchain, one kernel object
tree) and therefore one CI lane. DTBs may differ inside a family; the kernel
image may not.

| Family id | Targets | Kernel | Kernel cross | Userspace |
|---|---|---|---|---|
| `mt8163-arm32` | `radar_puffin`, `biscuit` | `arm`, `mt8163_arm32_defconfig`, `zImage` | ARMHF gcc-13 (`armhf-root`) | armhf |
| `mt8167-arm64` | `lidar` | `arm64`, `mt8167_arm64_defconfig`, `Image` | aarch64 gcc from `build/inputs/aarch64-cross-toolchain.lock.json` (#414) | armhf |

### 2.2 How a target joins a family

Recommended: an explicit descriptor field plus a small family registry.

- `release/targets/<id>.json` gains `"build_family": "mt8163-arm32"`
  (schema: `enum` of registry ids, required).
- New `release/build-families.json` (with a schema) holds family-level facts
  that do not belong to any one target:

```json
{
  "schema": "libreecho-build-families-v1",
  "families": {
    "mt8163-arm32": {
      "kernel_arch": "arm", "kernel_defconfig": "mt8163_arm32_defconfig",
      "kernel_image": "zImage", "kernel_cross": "armhf",
      "soc": "mt8163", "default_targets": ["radar_puffin"],
      "nightly_targets": ["radar_puffin", "biscuit"],
      "pr_policy": "always", "required": true
    },
    "mt8167-arm64": {
      "kernel_arch": "arm64", "kernel_defconfig": "mt8167_arm64_defconfig",
      "kernel_image": "Image", "kernel_cross": "aarch64-lock",
      "soc": "mt8167", "default_targets": ["lidar"],
      "nightly_targets": ["lidar"],
      "pr_policy": "paths", "required": false
    }
  }
}
```

- `target_registry.py` gains `family_of(target)`, `targets_of(family)` and
  `families_for(targets)`. The validator rejects a target whose `soc`, `arch` or
  `kernel.defconfig` disagrees with its family, and any family whose targets do
  not share one `(arch, defconfig)`. This replaces #414's
  `require_shared_kernel()`, which only rejects a mixed set at build time.

Why a field and not "derive from soc/arch": derivation hides the grouping, and
the day Biscuit gets its own DTS or a second arm64 board appears, a derived key
silently changes lanes and cache keys. An explicit field is reviewed in the PR
that changes it.

Cost of the field: the descriptor digest (`target_descriptor_sha256`) is
recorded in the boot image manifest (Platform `build_recovery_image.py:906`),
so adding a field changes the radar/biscuit image bytes. 0.15.0 changes those
descriptors anyway (6.18 DTB path, #399/#414), so land `build_family` in the
same shared PR before the 0.15.0 dev build. If the owner prefers no descriptor
change, the registry alone can map `family -> [targets]`; everything else in
this design is the same.

## 3. Job graph

### 3.1 Shape

One workflow run, a per-family matrix after the shared jobs.

```text
resolve-and-preflight (shared)  ── emits families matrix + per-family release requests
        │
        ├── contract-checks (shared, family-agnostic suites)
        ├── prepare-public-inputs (shared, armhf userspace only)
        │
        └── build-family  matrix: family ∈ selected families, fail-fast: false
               needs: resolve, contract-checks, prepare-public-inputs
               ├─ family contract suites (e.g. test_aarch64_toolchain)
               ├─ family-tagged public inputs (fetch-public-deps --targets)
               ├─ kernel cross (armhf root, or the aarch64 lock cache)
               ├─ UAPI headers (ARCH = family arch)
               ├─ kernel object tree (family cache key)
               ├─ userspace, UI (TARGET= per target), features
               ├─ boot image + OTA candidate per target, signing
               ├─ completeness gate per target
               └─ artifact  libreecho-<ref>-<sha7>-<family>
```

The family's kernel arch, defconfig, cross and cache namespace come from the
matrix entry, never from "the first target". `build.sh` is called once per
family with that family's targets; it refuses a target list that spans
families.

### 3.2 Shared versus per family

| Job / step | Shared or per family | Why |
|---|---|---|
| `resolve-and-preflight` | Shared | One source set per run: every family builds the same Platform/Linux/UI SHAs, which a product-wide version needs. It now also emits `families` (JSON matrix) and per-family `release_tag` suffix data. It fails the whole dispatch only for invalid input (unknown target, unaccepted target in `dev`/`prd`); that is input validation, not a Lidar build failure. |
| `contract-checks` | Shared, family-agnostic suites only | These test Product's Python on one commit. Family suites (aarch64 toolchain, Lidar descriptor and tools-profile tests) move into `build-family` so a Lidar-only test failure fails only the Lidar lane. |
| `prepare-public-inputs` | Shared | Both families use armhf userspace (musl, ARMHF root, neural deps, mDNS). Cache keys stay exactly as today, so the mt8163 lane keeps its warm caches. Inputs tagged for one target are **not** fetched here (see #414 below). |
| Family-tagged inputs, kernel cross | Per family (inside `build-family`) | A broken aarch64 lock or a Lidar-only download can then only fail the Lidar lane. Folding them into `build-family` avoids matrix job outputs, which GitHub overwrites across matrix legs. |
| Kernel, userspace, UI, image, features, OTA signing, completeness | Per family | The whole point. |
| Failure evidence | Per family | `build-failure-evidence-<run>-<attempt>-<family>`. |

### 3.3 Caches

| Cache | Key | Scope |
|---|---|---|
| public deps, musl toolchain, neural deps, mDNS packages | unchanged | shared, saved only by the shared job |
| family-tagged public inputs | `libreecho-family-inputs-v1-<family>-<hash of the family's input records>` | per family |
| aarch64 cross | `libreecho-aarch64-cross-v1-<os>-<lock hash>` (from #414) | `mt8167-arm64` only |
| kernel object tree | `libreecho-kernel-out-v3-<family>-<linux_sha>-<compiler sha>-<defconfig sha>-<cross root digest>-<hash of the family's descriptors>` | per family, computed from matrix values |
| component cache | save `libreecho-components-v7-<family>-<source_set_id>-<build files hash>`; restore keys own family first | per family save; the content-addressed entries make a read-only fallback to the other family's prefix safe if the owner wants faster cold Lidar builds |

No family ever saves a key another family restores as its primary key, so a
Lidar build cannot poison or evict a radar key it writes; the 10 GB repository
cache budget is the only shared resource (section 6).

Option for the cutover: keep the mt8163 kernel key string exactly as today
(`…-v2-parity-radar_puffin-biscuit-…`) for one release to avoid a cold kernel
build; the 6.18 move makes it cold once anyway, so the plain `v3-<family>` key
is simpler.

### 3.4 Signing environments

Decided (section 8, items 3 and 4): both families use the existing environments
`dev-build`, `dev-release` and `stable-release`, and the same OTA signing key.
There are no `*-mt8167-arm64` environments. Approving a signed build approves
every family's build in that run, so approval no longer separates Radar from
Lidar. A family is switched off by its `enabled` flag in
`release/build-families.json` (section 8, item 7), not by removing an
environment secret. The device's own `board`/`soc` checks inside the signed
manifest still stop a Lidar OTA from installing on Radar.

### 3.5 Selecting families

| Event | Families |
|---|---|
| `workflow_dispatch` | From `targets`, mapped through the registry. `targets=lidar` builds only `mt8167-arm64`; `targets=radar_puffin,biscuit,lidar` builds both legs. `dev`/`prd` refuse any target with `hardware_accepted=false` at resolve, before anything builds. |
| `schedule` (nightly) | One schedule. Every family with `nightly_targets` runs as its own job inside it; still `sandbox`, still never published (section 8, item 8). |
| `push` to `main`/`release/**` | Every family's `default_targets`. |
| `pull_request` | `mt8163-arm32` always. `mt8167-arm64` only when the PR touches Lidar paths or shared build paths (section 8, item 6; resolve diffs the PR file list against the family's path globs), or carries a `ci:all-families` label. |

Replace the `targets` default (`inputs.targets || 'radar_puffin'`, repeated in
four steps) with the resolved per-family target list in the matrix entry.

### 3.6 Isolating a failure

- `strategy.fail-fast: false` on `build-family`.
- No later job `needs` a family leg except publication, which filters per
  family (below).
- Lidar's check is not required on `release/*`. The `release-branches` ruleset
  has no required status checks today; if checks become required, only
  `build-family (mt8163-arm32)` and the shared jobs are listed until Lidar is
  accepted.
- The concurrency group stays per workflow+event+ref. A slow Lidar leg delays
  the next run on the same ref, but never cancels or alters the Radar leg.

**The publisher must stop gating on the overall run conclusion.** Today
`route-publication` requires `workflow_run.conclusion == 'success'`; with a
matrix, a failed Lidar leg makes the run `failure` and would block Radar's
publication. New rule:

1. `route-publication` runs for `success` **and** `failure`.
2. It lists the run's jobs through the API and requires the shared jobs to be
   `success`.
3. For each family requested in the run's release requests, it publishes only
   if `build-family (<family>)` is `success` and its artifact
   `libreecho-<ref>-<sha7>-<family>` exists exactly once.
4. A family that failed is reported in the job summary and omitted. No family's
   assets are ever touched by another family's step. This applies to `dev` and
   `prd` alike (section 8, item 5).

Because `publish-release.yml` always runs from `main`, this change has to reach
`main` before any per-family build runs a publishable dispatch, and it must
keep the old single-artifact shape (`libreecho-<ref>-<sha7>`) working for
`release/0.14.x`.

### 3.7 Rejected alternative: one workflow run per family

Two thin caller workflows (`build-mt8163-arm32.yml`, `build-mt8167-arm64.yml`)
around one reusable `_build-family.yml` would isolate run conclusions, re-runs
and queues completely, and `workflow_run` would work unchanged. Rejected as the
default because each run resolves the sibling SHAs on its own, so a release
built in two runs is not guaranteed to be one source set, and the shared
preparation runs twice. Worth revisiting if Lidar builds become slow or flaky
enough that queueing behind them hurts.

## 4. Publishing

### 4.1 Options

**(a) One GitHub Release per version, per-family asset sets and manifests.**
Tag stays `radar-puffin-vX.Y.Z` (and `radar-puffin-build-…` for dev). Each
family contributes its own complete asset set (`libreecho-lidar-vX.Y.Z-*`,
`libreecho-lidar-stable.ota.tar`, its own `SHA256SUMS`, `build.json`,
`release-completeness.json`, TWRP set), plus one per-family manifest
`libreecho-<tag>-family-<family>.json` listing its targets, prefixes,
descriptor digests and source SHAs. The product-wide `libreecho-<tag>-targets.json`
lists every target present.

**(b) Separate releases per family**, e.g. `lidar-v0.15.0`,
`lidar-build-…`, possibly prerelease-only while unaccepted.

### 4.2 Impact

| Consumer | (a) one release | (b) per-family tags |
|---|---|---|
| Device updater, stable | Unchanged URL. Platform adds `lidar` to the slug `case` in `libreecho-update-fetch`, `libreecho-update`, `libreecho-target-manifest`, and lets the signed manifest carry `soc=mt8167` and Lidar's boot size. Needed under both options. | **Breaks Radar/Biscuit** if a Lidar release is ever latest: `latest/download/libreecho-radar-puffin-stable.ota.tar` returns 404 for every field device. So Lidar releases must be `make_latest=false`, and Lidar devices need a new discovery (a `lidar-stable-channel` pointer, like the dev pointer). |
| Device updater, dev | Pointer `lidar-dev-channel` already fits `publish_dev_pointer.py` (`<slug>-dev-channel`); the tag regex and `${TAG#radar-puffin-}` naming keep working. | Tag regex (`:79`, `:347`) and the asset-name derivation change. |
| Feature payloads | Unchanged (`download/<manifest release>/…`). | Unchanged if the manifest names the Lidar tag; the Worker must allow it. |
| `dl.libreecho.org` Worker | Add `lidar` to `POINTER_TAG`; redeploy. | Also change `TAG`; until then every `lidar-v*` download 404s through the mirror, which the browser installer requires. |
| Browser installer | Add the Lidar profile (hidden until accepted, #394) and read Lidar's entry in `targets.json`. | A `lidar-v*` release without `targets.json` is offered to **Radar** users as a development build; the 30-release list fills twice as fast. |
| CLI installer | Add `lidar` to `TARGET_INDEX` and the board/arch checks (#403 does this). | Tag regex in five places plus prefix derivation; `run-one-shot.sh latest` would return the wrong family's release. |
| GH fallback mirror | Copy one release per version, as today. | Copy each family's release; the mirror repo's `latest` has the same clash. |
| Tag protection | `radar-puffin-v*` ruleset covers it. | New `lidar-v*` ruleset (human setting). |
| Release notes | One note per version with a section per family (`generate-release-notes.py` per family, Linux compare base per family). | One note per family release. |
| News feed | Unchanged (`radar-puffin-v` releases). | `generate-news.py` tag regex. |
| Stats | Add `hw: lidar`; versions shared. | Same. |
| OTA baseline (`fetch-ota-base.py`) | Per family "last release that carries this family" (see 4.4). | Per-family tag regex. |

Under both options Lidar needs the Platform slug changes; (b) additionally
needs a second discovery mechanism on devices and about ten regex changes, and
risks the 404 on every Radar unit if one flag is wrong.

### 4.3 Recommendation: (a), with per-family publish and carry-forward

Keep one product release per version. Each family publishes its own asset set
and manifest inside it. Reasons:

- Field devices (0.14.x included) find updates only through `releases/latest`;
  (a) keeps that path for every family, (b) puts it at risk.
- AGENTS.md requires one product-wide version, and "never reuse a published
  version for different source or artifact identities". One release per version
  binds each version to one source set across families.
- The naming scheme, prefixes, dev pointers and Installer-Web `targets.json`
  already describe a multi-target release; (a) adds a slug, not a mechanism.

What (a) needs that it lacks today:

1. **Per-family publication inside the release.** The publish job prepares
   each family's asset set in isolation (`prepare-*-release.py --family`), then
   assembles the families that passed (section 3.6). The product-wide
   `targets.json` is generated from the families actually included, after all
   of them are prepared, so it is never edited after upload.
2. **`latest` safety.** A release may be marked latest only if it contains a
   `libreecho-<slug>-stable.ota.tar` for **every accepted target**. Otherwise
   that target's devices get a 404 on their next check.
3. **Carry-forward** (below), so that a family missing from a version does
   not break rule 2 and does not force a rebuild of the other family.

### 4.4 Carry-forward: releasing one family without the other

A version that does not rebuild a family **carries that family forward**:

- The publisher copies, byte for byte, the family's previous stable alias
  `libreecho-<slug>-stable.ota.tar` from the release where it was last built,
  after verifying it against that release's `SHA256SUMS` and the signature
  check `release_completeness.check_assets` already runs.
- The family manifest for the carried family says
  `{"carried_from": "radar-puffin-v0.15.0"}` and lists only the alias.
- A device on that family downloads the alias, sees the same signed version
  and transaction id it already runs, and reports "up to date". Its feature
  payloads still resolve, because the signed manifest's `release` names the
  release where the payloads live.
- Fresh installs of a carried family follow `carried_from` to the real asset
  set. The CLI (`run-one-shot.sh latest`) and Installer-Web (`targets.js`)
  learn that one field.

With that, **a Lidar fix can release without a Radar release**: it becomes the
next patch version (say 0.15.2) containing Lidar's new asset set and
Radar/Biscuit carried forward from 0.15.1. Radar needs no rebuild and no
hardware pass, because nothing a Radar device downloads changes. The reverse
also holds. The release note says per family what changed, and "Echo / Echo
Dot: no change, stays on 0.15.1".

Version numbering: one SemVer sequence for the product. A version may rebuild
one family or all of them; it never means different sources for different
families. A family that skips versions just carries forward.

Carry-forward is in 0.15 (section 8, item 2). If a Lidar-only fix had to ship
before it exists, it would ship in the next product patch with Radar/Biscuit
rebuilt from unchanged sources. With the isolation check
from #405/#406 proving their images byte-identical apart from metadata, their
release-candidate pass shrinks to smoke plus OTA.

### 4.5 Option (b) if the owner prefers it

Workable only with: Radar keeps `radar-puffin-v*` and `latest`; Lidar tags
`lidar-vX.Y.Z` / `lidar-build-…` always published with `make_latest=false`;
Lidar devices discover stable through a mutable `lidar-stable-channel`
pointer; a `lidar-v*` tag ruleset; regex changes in the updater, Worker,
Installer-Web, CLI, news and `fetch-ota-base`; and a written exception to the
"one product-wide version" rule. It is more change for less safety than (a).

## 5. Gates

| Gate | Rule |
|---|---|
| `hardware_accepted=false` | Blocks `prd` **and** `dev` publication for that family (owner decision). Enforced three times: `resolve-and-preflight` refuses `dev`/`prd` dispatches naming such a target; `release_route.py` returns `none` for that family; `prepare-*-release.py` fails closed. #414 only gates stable. Until acceptance, Lidar is built as `sandbox` (unsigned) or `sandbox` + `sandbox_signing=signed` (signed artifact, owner-approved environment, Actions artifact only, 3-day retention) for hardware testing. Its dev pointer and stable alias do not exist. |
| Accepted family, `dev` | Owner approves the shared `dev-release` environment (section 8, item 4); publication as a dev prerelease; pointer advance stays manual per family (`advance-v3-pointer` with `target`, which gains `lidar`). |
| Accepted family, `prd` | `validated_dev_build` per family (the family's own dev build tag); promotion parity per family; owner approves the shared `stable-release` environment. A failed family is
omitted and reported, not blocking (section 8, item 5). |
| `latest` | Set only when every accepted target has a stable alias in the release (built or carried). |
| Human approvals | Environments (`dev-release`, `stable-release`, `ota-signing`; shared, section 8 item 4); workflow, ruleset and environment changes merge by the owner only (AGENTS.md merge gate rule 4). |

## 6. Migration, as ordered PRs

H = human merge (workflows, release/signing tooling, policy). All Product PRs
target `release/0.15.0` unless noted; `publish-release.yml` also needs `main`.

| # | Repo | PR | Merge |
|---|---|---|---|
| 1 | Product | Family registry: `release/build-families.json` + schema, `build_family` in `radar_puffin.json`/`biscuit.json`, `target_registry.family_of/targets_of/families_for`, validator, tests. No workflow change. | agent (after review) |
| 2 | Product (`main` first, then `release/0.15.0`) | `publish-release.yml` + `release_route.py`: route per family by job conclusion, accept `libreecho-<ref>-<sha7>-<family>` and the old name, publish families independently, `latest` rule. Backward compatible with 0.14.x runs. | **H** |
| 3 | Product | `build-release.yml`: resolve emits the families matrix; `build-image` becomes `build-family` matrix (`fail-fast: false`), family-keyed caches, per-family artifacts and environments; nightly/push/PR family selection; `build.sh` refuses cross-family target lists. mt8163 output byte-identical apart from metadata. | **H** |
| 4 | Product | Per-family prepare: `prepare-dev-release.py`/`prepare-stable-release.py`/`combined_release.py` assemble per-family manifests; `assert_parity` per family (from #414); `soc`/`architecture`/`boot_size` from descriptor or family instead of the `mt8163`/`armv7`/16 MiB literals in `ota_v3_product.py`, `plan-target-manifest.py`, `ota_v2_product.py`, `release_completeness.py`. | **H** (release tooling) |
| 5 | Product | Rebased #414 as the arm64 lane of PR 3 (see below). | **H** |
| 6 | Product | `hardware_accepted` gate at resolve and route, for `dev` and `prd`. | **H** |
| 7 | Platform | Updater slug `lidar` in `libreecho-update-fetch`, `libreecho-update`, `libreecho-target-manifest`; signed-manifest `soc`/boot size per target (in the mt8167 profile per #405, no runtime branch in shared scripts). | H if it touches OTA/bootctl (it does) |
| 8 | Installer-Web | Worker `POINTER_TAG` gains `lidar`; `targets.js` reads per-family manifests and `carried_from`; Lidar profile stays hidden (#394). Worker redeploy is a human step. | agent PR, human deploy |
| 9 | Linux | `checks.yml` `target_artifacts`: arm64 lane (`Image`, `arch/arm64/boot/dts/<dtb>`, artifact names not hardcoded `arm32`). | agent |
| 10 | libreecho-stats | `hw: lidar`. | agent |
| 11 | Product | Carry-forward (section 4.4) in prepare/publish, CLI installer and `run-one-shot.sh`. In 0.15 (section 8, item 2), before the 0.15.0 cut. | **H** |
| 12 | Docs | `docs/RELEASING.md`: per-family dev/stable steps, mirror copy unchanged. | agent |
| 13 | Worker, Installer-Web, Platform, Product, CLI | **Tag rename, phase 1** (section 9.5): every consumer accepts both the `radar-puffin-*` and `libreecho-*` patterns and derives asset prefixes from slug and version, not from the tag. No publisher change. Worker deploy and Platform OTA are human steps. | **H** for Worker deploy, Platform OTA and release tooling; agent for the rest |
| 14 | Product | **Tag rename, phase 2** (section 9.5): publish `libreecho-v*`, `libreecho-build-*` and `libreecho-nightly-*` tags, with the Worker alias for old dev tags. Human first adds the new tag patterns to the `release-tags` ruleset. | **H** |
| 15 | Product | **Tag rename, phase 3**: remove the old patterns once no supported consumer needs them. | **H** |

PRs 1-3 can land before any Lidar code: with only `mt8163-arm32` registered the
matrix has one leg and the release is unchanged. That is the moment to prove
radar/biscuit byte-identity (apart from metadata) with the #406 comparison.

### What to ask Tom in #403 / #414

Keep from #414:

- `build/inputs/aarch64-cross-toolchain.lock.json` and `build/ci/aarch64_toolchain.py`
  (the authenticated lock, verified on cold and restored paths).
- The per-arch kernel block in `build.sh` (`KERNEL_ARCH`, `KERNEL_IMAGE_NAME`,
  `KERNEL_CROSS`, `KERNEL_DTB_FILE`, defconfig from the descriptor).
- `fetch-public-deps.py --targets` / `select_inputs()` for target-tagged inputs.
- `assert_parity` grouping by kernel identity; `canonical_parser_relative(target)`;
  `soc` from the descriptor.

Change:

1. **Kernel cache key reads an unset variable.** The "Compute kernel cache key"
   step reads `LIBREECHO_TARGETS`, but only the previous step sets it in `env`,
   so every run computes the key from `radar_puffin` (arm compiler, arm
   defconfig) even for Lidar. Take arch, defconfig, compiler and cross digest
   from the family matrix entry instead.
2. **Arch follows only the first target** (`resolve`, UAPI export, kernel key,
   `build.sh` line 401). With families, each leg has exactly one arch; drop
   the first-target logic and `kernel_arch` as a run-level output.
3. **Missing test module.** `contract-checks` lists
   `build.tests.test_target_descriptor_tools_profile`, which #414 does not add
   (it is in #403), so the suite fails with an import error. Move family suites
   (`test_aarch64_toolchain`, that one) into the family leg and add them in the
   PR that adds the module.
4. **`target_artifacts` needs arm64** (LibreEcho-Linux `checks.yml`): it
   hardcodes `libreecho-linux-arm32-…`, `arch/arm/boot/zImage` and
   `arch/arm/boot/dts/…`. Lidar's kernel artifacts need the arm64 paths.
5. The public-deps cache key gains `inputs.targets`, which splits the shared
   cache per target list and changes Radar's key. Keep the shared key as is;
   fetch Lidar-tagged inputs in the Lidar leg under a family key.
6. The aarch64 cross and `aarch64-root` artifact live in the shared
   `prepare-public-inputs` job; move them into the Lidar leg so a lock problem
   fails only Lidar.
7. `release_route.py` gates only `prd` on `hardware_accepted`; the owner wants
   `dev` gated too.
8. `LD_LIBRARY_PATH` for the Radar build gains the aarch64 root path; set it
   only in the arm64 leg (isolation, #405).
9. `ota_v3_product.validate_plan` still pins `architecture: armv7` (correct,
   userspace) and `boot_size: 16777216`; confirm Lidar's boot partition size
   or take it from the descriptor.

## 7. CI cost

Measured on hosted `ubuntu-24.04` (the repository is public, so minutes are
not billed; the limits are wall clock, 20 concurrent jobs, and the 10 GB cache):

| Run | Today (mt8163 only) | After (both families) |
|---|---|---|
| Warm dispatch | resolve <1 min, contract 3 min, prepare 2-3 min, build-image 6-12 min (runs 44079278732, 43809796420): ~15 min wall, ~20 job-min | mt8163 leg unchanged; Lidar leg estimated 10-15 min warm (arm64 kernel restored, components restored). Wall clock is the slower leg; job-min ~+60 %. |
| Cold (new kernel or inputs) | prepare ~20 min, build-image ~28-30 min (runs 46238376875, 46187912965): ~50 min | Lidar leg cold not measured; estimate 40-60 min (arm64 kernel and a userspace rebuild under its own component key). Running in parallel, wall clock grows by the difference only. |
| PR | one leg | one leg unless Lidar paths change (section 3.5) |
| Nightly | radar_puffin, sandbox | both families, sandbox: one extra leg per night |
| Cache | 5.0 GB of 10 GB in use: public deps ~980 MB per inventory, components ~430 MB per source set, kernel ~57 MB, musl 103 MB, neural 64 MB | + per source set: components ~430 MB, kernel ~60-100 MB, aarch64 cross ~150 MB (estimate). Expect evictions of older source sets sooner; keep `restore-keys` prefixes so a miss falls back to the newest. |

The Lidar estimates are not measured; the first sandbox run of PR 3 + #414
should record them.

## 8. Decisions (owner, 2026-12-01)

The owner answered every open question from the first draft. The sections above
are changed to match. Already decided before this round: no Lidar dev or stable
publishing while `hardware_accepted=false`; `radar_puffin` and `biscuit` are one
family; Lidar is its own family.

1. **Publishing: (a).** One GitHub Release per version, with per-family asset
   sets and manifests (section 4.1). Option (b) is rejected.
2. **Carry-forward: in 0.15.** Migration PR 11 moves into 0.15 and must merge
   before the 0.15.0 cut (section 4.4).
3. **Signing key: shared.** Lidar uses the same OTA signing key as Radar. The
   mt8167 image gets no new trust root. Platform PR 7 keeps the slug, `soc` and
   boot-size work only.
4. **Signing environments: shared.** Lidar reuses `dev-build`, `dev-release` and
   `stable-release`. There are no separate Lidar environments (section 3.4).
   Consequence: one approval covers every family's signed build in that run, so
   a family is switched off with its `enabled` flag (item 7), not by removing an
   environment secret.
5. **Stable run with a failed family.** The families that passed publish
   automatically, for `dev` and `prd` alike. The failed family is reported in
   the job summary. Consequence: a family with an earlier stable alias carries
   it forward (4.4). A family with none is absent from that version, and the
   `latest` rule (section 5) covers only accepted families.
6. **Lidar CI.** Lidar builds on PRs only when Lidar or shared build paths
   change, and nightly. The `ci:all-families` label stays as proposed in 3.5.
7. **Family membership.** A `build_family` descriptor field plus
   `release/build-families.json` (section 2.2). The registry also gets an
   `enabled` flag, default true, which switches a family off (item 4).
8. **Nightly.** One schedule. Each family is its own job inside it. No cron per
   family.
9. **Tag names.** Renamed to a product-neutral scheme (section 9). Asset names
   do not change.

## 9. Tag rename

### 9.1 Problem

Release tags are `radar-puffin-vX.Y.Z`, `radar-puffin-build-…` and
`radar-puffin-nightly-…`. The product is no longer one board, so the tag names
a board. Renaming the tag is a breaking change for every consumer that parses it,
so this section lists each consumer and a transition that keeps field devices
working.

### 9.2 Scheme (proposed, for owner confirmation)

| Kind | Tag | Example | Asset prefix (unchanged from today) |
|---|---|---|---|
| Stable | `libreecho-vX.Y.Z` | `libreecho-v0.15.0` | `libreecho-<slug>-vX.Y.Z-*` |
| Dev build | `libreecho-build-<sha7>-<source-set-16>-<artifact-set-16>` | `libreecho-build-83bee8c-…` | `libreecho-<slug>-build-…-*` |
| Nightly | `libreecho-nightly-<sha7>-<16>-<16>` | `libreecho-nightly-…` | `libreecho-<slug>-nightly-…-*` |
| Board pointer | `<slug>-dev-channel` (unchanged) | `radar-puffin-dev-channel` | (see 9.6) |

Rules:

- **Asset prefix comes from the slug and the version or build id, never from the
  tag.** For Radar this gives `libreecho-radar-puffin-v0.15.0-*`, which is the
  name today's assets already use, so assets, `SHA256SUMS` and existing download
  URLs stay byte-identical. Today's derivation `libreecho-<tag>` and the
  `${TAG#radar-puffin-}` string cuts are what must go.
- **No collision.** Checked 2026-12-01: `aslater3/LibreEcho` has 196 tags and
  none starts with `libreecho`; `LibreEcho/LibreEcho` has 3 tags
  (`radar-puffin-v0.14.4`–`v0.14.6`).
- **Protection gap.** The `release-tags` ruleset (id 24846269) covers only
  `refs/tags/v*` and `refs/tags/radar-puffin-v*`. The new patterns are not
  protected. A human adds them before phase 2.

### 9.3 Consumer table

Read on Platform `release/0.15.0` (current head), Installer-Web `main`,
Docs `main`, `libreecho-stats` `main`, `LibreEcho/LibreEcho` (via `gh api`),
and Product at this PR's base `98b535a` (`release/0.15.0` has since moved to
`b7f60a0`; its only changes are `CONTRIBUTING.md` and `docs/porting/README.md`,
with no tag lines).

"Breaks if new tags ship first" means: before phase 2, with a publisher that
emits new tags.

| # | Consumer (file:line) | Pattern used | Field dependency | Breaks if new tags ship first? |
|---|---|---|---|---|
| 1 | Platform `tools/mt8163-arm32/initramfs/libreecho-update-fetch:299` | `$RELEASE_BASE/latest/download/libreecho-<slug>-<channel>.ota.tar`. Ignores the tag. | Every stable check on every device | **No** |
| 2 | Platform `libreecho-update-fetch:339, 348, 79` | Dev pointer `download/<slug>-dev-channel/release-pointer-v3.txt`; line 1 must match `^radar-puffin-(build\|nightly)-…$` (348); candidate check at 79 | Dev-channel devices on 0.14.x | **Yes.** The pointer is rejected (`dev_discovery_tag`) and dev updates stop. Fails closed. |
| 3 | Platform `libreecho-update-fetch:321` | Dev OTA URL `download/<tag>/libreecho-<slug>-${DEV_RELEASE_TAG#radar-puffin-}.ota.tar`: the asset name is derived from the tag | Dev-channel devices | **Yes** (with 2). New code must derive from the new tag's build id |
| 4 | Platform `libreecho-generation:394` | Feature payloads `$release_base/download/<signed manifest release>/<asset>`. The tag comes from the signed manifest. `release_base` is `dl.libreecho.org` (`libreecho-update-fetch:45`) or GitHub | Every device fetching features | **Yes**, through row 5 |
| 5 | `dl.libreecho.org` Worker, Installer-Web `mirror/worker/src/worker.js` | `POINTER_TAG` line 25 (`radar-puffin\|biscuit`-dev-channel only); `TAG` line 27 `^radar-puffin-(v…\|nightly-…\|build-…)$`, applied to `/<tag>/<asset>` and `/download/<tag>/<asset>` at 138 and 124–148. Anything else is a 404 | 0.14.x devices (rows 2–4) and browser or CLI downloads through the mirror | **Yes: 404 for new tags.** The Worker must accept both patterns before the first new-tag release. Human deploy |
| 6 | Installer-Web `js/release.js:52, 96, 101, 110–117` | `TAG_PATTERN`; `assetPrefix(tag) = libreecho-${tag}` (96) used for `…-SHA256SUMS`; `releases?per_page=30`; stable only when the kind starts with `v`, otherwise "development" | Browser installer copies already served | **Yes.** Old copies show new releases as development or hide stable ones. Fixed by the new copy |
| 7 | Installer-Web `js/targets.js:134–136, 148, 157` | `isStableReleaseTag` = `^radar-puffin-v…$`; Radar prefix `prefix: libreecho-${tag}` (157) | New browser installer | **Yes, as a build-time trap:** `libreecho-v0.15.0` gives the prefix `libreecho-libreecho-v0.15.0`. Derive from slug and version |
| 8 | Installer-Web `js/profiles.js:14` | `tagPattern: /^radar-puffin-(v…)$/`; no caller found in `js/` | None found | No |
| 9 | CLI `tools/libreecho-install.py:33, 470, 958–961, 2019–2027, 2084, 2125–2127` | `RELEASE` regex (33) enforced in three places (2084, 2019–2027, 2125); `target_asset_prefix` (958–961) builds `libreecho-<tag>` for Radar; `reuse_alias` (470) | Installer copies that users already have | **Yes.** Old copies reject new tags. Explicit `radar-puffin-*` tags keep working on old copies |
| 10 | `tools/run-one-shot.sh:99, 110, 120, 128` | `releases/latest` lookup (99), then tag regex (120); prefix `libreecho-${slug}-${TAG#radar-puffin-}` (110, 128) | Fresh installs via `latest` | **Yes**: `latest` resolves to a rejected tag. Explicit old tags still work |
| 11 | Platform `tools/mt8163-arm32/initramfs/libreecho-ping:118–123` | Short SHA from the tag, `radar-puffin-(build\|nightly)-…`; returns no value when it does not match (`return 1`) | Telemetry field only | Degrades: no short SHA is sent. Does not block |
| 12 | Platform `libreecho-target-manifest:143` | Generic token check on `release` | Every device that verifies a manifest | No. Any token passes; not a break found |
| 13 | Product `.github/workflows/build-release.yml:162, 174, 246, 259, 1369`; `publish-release.yml:54, 243–244`; `build/build.sh:487` | Tag output and release notes path `release/radar-puffin-vX.Y.Z.md`; validated dev build regex; release lookup by tag; immutable-tag check | Product CI | Product-side; change with the publisher in phase 2 |
| 14 | Product `build/ci/fetch-ota-base.py:22–24, 161, 204, 221` | `STABLE_TAG`, `DEV_TAG`, `DEV_CHANNEL`, `'radar-puffin-v' + build_release` | Baseline for the OTA build | Yes if the publisher changes first. Accept both |
| 15 | Product `build/ci/ota_v3_product.py:30, 71`; `ota_v2_product.py:666`; `release_completeness.py:34`; `target_registry.py:100`; `release_route.py:41`; `prepare-stable-release.py:164`; `publish-stable-release.sh:10`; `prepare-dev-release.py:94, 387`; `prepare-twrp-installs.py:34`; `publish_dev_pointer.py:21, 43` | Regexes and tag construction. `ota_v3_product.py:71` requires `plan['release'] == 'radar-puffin-v' + version` | Signed plan and manifest `release` values | Product-side; each needs both patterns in phase 1 |
| 16 | Product `build/ci/generate-release-notes.py:18, 186`; `generate-news.py:55–62`; `publish-news.yml:99` | Stable tag regex; base tag; news reads generic `tagName` with no regex; `news-feed` tag | News and release notes | No for news (generic). Release-note tag regex needs both patterns |
| 17 | Product `tools/prepare-release.py:15`, `tools/prepare-sbom.py:14`, `release/provenance.schema.json:9`, `docs/RELEASING.md:179, 239`, `tools/README.md:177`, `SECURITY.md`, `README.md:143` | Regexes, schema pattern and documentation examples | Operators and docs | No (not devices). Update in phase 2 |
| 18 | `libreecho-stats` `src/worker.js:7, 45, 66` | `HW` is `radar`/`biscuit`; `ver` is bare SemVer from the device. Reads no tag | Opt-in ping counter | No |
| 19 | LibreEcho-Docs `index.html` (release links, `releases/download/radar-puffin-v0.14.x/…`); `README.md:68`; `tests/site-check.py:55, 190–194, 230` | Hard-coded radar tags and asset names; the site check asserts them | Public site, not devices | No. Old links stay valid because old tags stay published. Site check updated in phase 2 |
| 20 | GH fallback mirror `LibreEcho/LibreEcho` | Three radar tags, copied by hand; `releases/latest` = `radar-puffin-v0.14.6` | Mirror copies | No. Copy step uses the new tags in phase 2 |

Human settings: the `release-tags` ruleset (add the new patterns), and a
decision on the board pointers (9.6).

### 9.4 Field-device risk found

1. **Stable OTA: no change.** Row 1 uses `latest/download/<asset>`, which ignores
   the tag. This is the main path, and it is safe.
2. **Worker 404 (row 5): blocker.** The mirror rejects `/download/<new tag>/…`.
   0.14.x devices fetch feature payloads through the mirror (rows 4 and 5). A new
   tag must not be published until the Worker accepts both patterns.
3. **0.14.x dev channel (rows 2–3): fails closed.** The pointer is rejected and
   dev devices stop receiving dev builds. Phase 2 keeps the old pointer line
   and adds the Worker alias (9.5), so these devices keep working.
4. **Installers already in the field (rows 9, 10, 6).** Old CLI copies reject
   new tags, and fresh installs via `latest` break. Explicit `radar-puffin-*`
   tags keep working, and those tags stay published. Old browser copies list new
   stable releases as development. This cannot be fixed on old copies, so the
   old tags stay published and the docs point to them.
5. **Build-time trap (row 7).** Installer-Web derives the prefix from the tag, so
   a new tag would produce `libreecho-libreecho-v0.15.0`. This must be fixed
   before any new-tag release.
6. **Telemetry (row 11).** Dev builds lose their short SHA in ping. Not blocking.

### 9.5 Transition

- **Phase 1: accept both, no publisher change (PR 13).** Worker `TAG` and
  `POINTER_TAG` (human deploy); Installer-Web `release.js`, `targets.js` and
  `profiles.js` (prefix from slug and version); CLI `install.py` and
  `run-one-shot.sh`; Platform `libreecho-update-fetch`, `libreecho-ping` and the
  dev OTA name, derived from either tag form (Platform OTA, human); Product rows
  13–17. Phase 1 also adds the new patterns to the `release-tags` ruleset
  (human).
- **Phase 2: switch the publisher (PR 14).** Stable and dev tags become
  `libreecho-*`. The board pointer keeps line 1 in the old form
  (`radar-puffin-build-…`) and the Worker maps `/download/radar-puffin-build-X/…`
  to the `libreecho-build-X` release. Asset names are the same in both, so the
  alias is only a tag path change. Stable is unaffected.
- **Phase 3: remove the aliases and old patterns (PR 15).** Only when no
  supported device or installer needs them. Old tags stay published forever,
  because they are immutable.

### 9.6 Owner questions raised by the survey

1. Confirm the scheme in 9.2, including the asset prefix rule.
2. Board pointers `radar-puffin-dev-channel` and `biscuit-dev-channel` contain
   the board slug, not the product name. Keep them (recommended, since renaming
   breaks 0.14.x dev devices) or rename them?
3. Confirm the Worker alias for 0.14.x dev devices in phase 2, and when phase 3
   removes it.
