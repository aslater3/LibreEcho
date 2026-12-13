# Lidar GitHub OTA backend

The product release remains one `radar-puffin-build-*` (development) or
`radar-puffin-vX.Y.Z` (stable) tag. Never invent `lidar-build-*` releases.
Lidar assets use `libreecho-lidar-<build/version>-*`; its signed manifest board
is `lidar`, SoC `mt8167`, and kernel architecture `arm64`. The userspace is
still ARM32. The shared target descriptor is not hardware acceptance evidence.

## Producer and publisher

`build-release.yml` builds each selected kernel family independently. Each
artifact records both its family-local `targets` and product-wide
`requested_targets`. The legacy ARM32 artifact keeps its unsuffixed name;
Lidar's artifact adds `-mt8167-arm64`.

The publisher downloads these into separate directories, never overlays
same-named run files, and runs `collect_release_artifacts.py`. Collection
rejects absent requested families, unexpected artifact names, mismatched
requests, and disagreeing staged recovery builders before normalizing the
request. It keeps one byte-identical recovery builder closure. The existing
combined preparer checks source-set and shared-feature parity and signs/shares
one product tag across targets. Lidar AirPlay remains a target variant.

The target's checksum inventory covers its boot, signed OTA, public key,
feature plan/inventory, complete content-addressed features, provenance,
installer, initial-install bundle and build metadata. Lidar has no ARM32 TWRP
bundle: combined publisher validation requires TWRP only for Radar/Biscuit and
rejects stray Lidar recovery files.

## Discovery and mirror handoff

- Dev: `lidar-dev-channel/release-pointer-v3.txt`, containing the immutable
  shared build tag and Lidar OTA SHA-256 (two newline-terminated lines).
- Stable: `latest/download/libreecho-lidar-stable.ota.tar`, a byte-copy of
  `libreecho-lidar-vX.Y.Z.ota.tar` in the shared stable release.
- Advancement is a separate protected manual publisher action, only after
  operator validation. Publishing immutable development assets does not move
  any target's pointer. Source inventory, signature and complete target closure
  are rechecked before mutation and the uploaded pointer is read back.
- After successful publication, the publisher creates a `*-mirror-handoff-*`
  Actions artifact containing `mirror-handoff.json`. It records the exact
  GitHub asset URLs, sizes/hashes and per-target discovery contract. Its status
  is `PREPARED_NOT_SYNCED`, never a claim of R2 sync or pointer advancement.
  Cloudflare Worker route support, mirror execution and deployment belong to
  the independently owned Installer-Web lane; no Worker code is changed here.

## Required main-only activation (human merge)

**A merge of this PR into `release/0.15.0` is insufficient.** GitHub executes
`workflow_run` using `.github/workflows/publish-release.yml` from default branch
`main`; its checkout then loads preparation scripts from the producer's exact
`head_sha`. The old main YAML only selects the unsuffixed ARM32 artifact and
cannot publish a Lidar-only or cross-family build correctly.

Before an authorized Lidar publication, open a separate workflow-only PR to
`main` carrying this change's `publish-release.yml` diff: the three isolated
family downloads/collection calls, family-aware artifact lookup, optional
mirror handoff steps, and Lidar manual pointer choice. Do **not** merge
`release/0.15.0` to `main` or copy the entire release workflow history.
The helper calls are file-existence gated so older built commits retain their
single-family publisher path. The manual pointer job checks out the dispatched
ref, not a producer `head_sha`: until compatible Product scripts/descriptor
exist on main, dispatch it explicitly on the approved release ref. The dropdown
itself is unavailable until the workflow-only main patch lands.

## Gates deliberately left closed

`release/targets/lidar.json` remains `hardware_accepted: false`. Both dev/prd
publication routing and stable preparation continue to reject Lidar until a
separate reviewed hardware-acceptance change. Tests simulate that future
acceptance only in memory to exercise stable packaging without changing the
descriptor. No release or pointer is created by the tests.

Never publish failed sandbox run `48988270855`, promote sandbox requests, or
use its assets as a source. This backend does not authorize dispatch,
publication, merge, mirror deployment, full local image build or hardware work.

Host regression: `python -m unittest build.tests.test_lidar_ota_backend
build.tests.test_publish_dev_pointer tools.test_build_release_workflow` with
CPython 3.11, reviewed PyNaCl wheel closure, squashfs-tools, and
`LIBREECHO_PLATFORM_SRC` pointing at a read-only compatible Platform checkout.
All packaging/signing fixtures are synthetic test inputs, not image or
hardware acceptance evidence.
