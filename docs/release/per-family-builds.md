# Per-family build and publish pipelines (design)

Status: **design only, owner decision needed.** Nothing in this document is
implemented. It covers #394 (Echo Plus 2nd Gen / Lidar adoption), applies the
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

`environment.name` may use the matrix context. Proposed:

- `mt8163-arm32`: unchanged names `dev-build`, `dev-release`, `stable-release`.
- `mt8167-arm64`: `dev-build`, `dev-release-mt8167-arm64`,
  `stable-release-mt8167-arm64`, each with the owner as required reviewer.

Approving Radar's signed build never approves Lidar's, and the Lidar signing
lane can be disabled by removing its environment's secret without touching
Radar. Whether Lidar uses the same OTA signing key is an open question
(section 7); the device's own `board`/`soc` checks inside the signed manifest
already stop a Lidar OTA from installing on Radar.

### 3.5 Selecting families

| Event | Families |
|---|---|
| `workflow_dispatch` | From `targets`, mapped through the registry. `targets=lidar` builds only `mt8167-arm64`; `targets=radar_puffin,biscuit,lidar` builds both legs. `dev`/`prd` refuse any target with `hardware_accepted=false` at resolve, before anything builds. |
| `schedule` (nightly) | Every family with `nightly_targets`; still `sandbox`, still never published. Optionally a separate cron per family. |
| `push` to `main`/`release/**` | Every family's `default_targets`. |
| `pull_request` | `mt8163-arm32` always. `mt8167-arm64` when the PR touches Lidar paths or shared build code (resolve diffs the PR file list against the family's path globs), or carries a `ci:all-families` label. |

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
   assets are ever touched by another family's step.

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

Until carry-forward exists, a Lidar-only fix ships in the next product patch
with Radar/Biscuit rebuilt from unchanged sources. With the isolation check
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
| Accepted family, `dev` | Owner approves that family's `dev-release*` environment; publication as a dev prerelease; pointer advance stays manual per family (`advance-v3-pointer` with `target`, which gains `lidar`). |
| Accepted family, `prd` | `validated_dev_build` per family (the family's own dev build tag); promotion parity per family; owner approves `stable-release*`. |
| `latest` | Set only when every accepted target has a stable alias in the release (built or carried). |
| Human approvals | Environments (`dev-release*`, `stable-release*`, `ota-signing`); workflow, ruleset and environment changes merge by the owner only (AGENTS.md merge gate rule 4). |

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
| 11 | Product | Carry-forward (section 4.4) in prepare/publish, CLI installer and `run-one-shot.sh`. Can follow 0.15.0. | **H** |
| 12 | Docs | `docs/RELEASING.md`: per-family dev/stable steps, mirror copy unchanged. | agent |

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

## 8. Open questions for the owner

1. **Publishing:** (a) one release per version with per-family assets and
   carry-forward (recommended), or (b) per-family tags?
2. **Carry-forward now or later?** Until it exists, a Lidar-only fix needs a
   product patch with Radar/Biscuit rebuilt unchanged (smoke + OTA pass).
3. **Same OTA signing key** for both families, or a separate Lidar key (needs a
   new trust root in the mt8167 image and a separate environment secret)?
4. **Environments:** create `dev-release-mt8167-arm64` and
   `stable-release-mt8167-arm64`, or reuse `dev-release`/`stable-release`?
5. **Stable with a failed family:** publish the families that passed
   automatically (fits "never block Radar"), or fail the `prd` publish and
   re-dispatch without the failed family (more explicit)? The design assumes
   the former for `dev` and asks for `prd`.
6. **PR builds for Lidar:** always, only when Lidar/shared build paths change
   (proposed), or only nightly?
7. **Descriptor field** `build_family` (changes the descriptor digest once, in
   0.15.0) or a registry-only mapping?
8. **Nightly:** one schedule building both families, or separate crons?
9. **Lidar asset naming:** keep `libreecho-lidar-<tag minus radar-puffin->-*`
   under `radar-puffin-*` tags (no change to any regex), or rename the product
   tag prefix in a future breaking release?
