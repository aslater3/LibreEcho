# LibreEcho public release closure

This directory contains public, hardware-agnostic release metadata and the
checks that generate it. It must never contain a per-device deployment record,
private build manifest, signing key, Wi-Fi configuration, vendor firmware,
Amonet/BROM wrapper image, calibration data, or local filesystem path.

## Release boundary

Hosted main-branch builds produce a bounded `dev`-channel prerelease. Pull
requests remain unsigned validation-only builds, but successful pushes to
`main` and manually dispatched `dev` builds produce the
same signed development asset set from the exact verified Product workflow
artifact. This includes a signed development OTA plus the complete fresh-install
set. Development releases contain an initial-install
bundle, installer, public OTA key, release notes, five feature payloads/manifests,
and a complete SHA-256 inventory, so controlled fresh-install testing does not
require creating a stable Product release.

Scheduled builds are unsigned sandbox canaries, retain Actions artifacts for
3 days, and never publish a release or advance discovery.

A development initial-install test uses the immutable published build tag:

```bash
python3 libreecho-<full-release-tag>-installer.py one-shot \\
  --release-tag <full-release-tag> \\
  --fastboot-serial auto --slots both --execute-hardware
```

For example, a development release tag has the form
`radar-puffin-build-<product-sha>-<source-set-id>-<artifact-set-id>`.

A signed development release is usable only by devices deliberately switched to
the `dev` OTA channel. It remains a GitHub prerelease, is never marked `latest`,
and makes no stable-product, flashing, deployment, or hardware-acceptance claim.


A complete `community-noncommercial` release has two layers:

**Normal public downloads** contain:

- a signed OTA archive;
- one initial-install bundle containing the boot image, feature payloads, and
  manifests; and
- a checksum file covering those user-facing artifacts.

**Compliance materials** are retained privately and furnished to recipients on
request:

- the corresponding-source and relink offers for the exact candidate;
- `THIRD_PARTY_NOTICES.md` and embedded payload notices;
- the generic release provenance; and
- the SPDX SBOM for the exact assembled artifacts.

The request-based materials are part of the release-closure record even
though they are not normal public download assets. The `community-noncommercial`
scope includes all five payloads and is cleared only when the microWakeWord
Apache-2.0 attribution and exact source/relink offer are retained and can be
furnished to recipients. Neither scope is a publication or hardware-acceptance
claim by itself.

The four MT8163 connectivity firmware files are **owner-device-local inputs**.
They are never stored in this repository, CI artifacts, OTA archives, or GitHub
Releases. An installer may extract them locally from an owner device only after
identity/path/hash checks and must never upload them.

## Fail-closed component policy

`components.json` is an allowlist, not a list of suggestions. Redistributed
`source-release`, `core-image`, and `separate-payload` records must have
`release_status: cleared`, an SPDX expression, a public download location, a
source offer, and public evidence. A component with `allowed_release_scopes` is
included only in those named scopes. Owner-local or user-supplied dependencies
must use `release_status: not-redistributed` and are omitted from redistributed
SPDX packages.

The wakeword payload is deliberately separate. Its microWakeWord models and
runtime are Apache-2.0, and the payload keeps the upstream LICENSE and NOTICE
attribution. The payload stays scoped to `community-noncommercial` until it is
rebuilt and its source offer regenerated. The TTS voices remain separate
CC-BY-SA-4.0 assets. These conditions are presented in the release notes and
embedded legal text; they are not hidden behind the MIT license used by
LibreEcho-authored product code. Do not describe a `community-noncommercial`
release as permitting unrestricted commercial reuse.

Amonet support remains an external user-supplied integration. LibreEcho does
not publish upstream Amonet archives, signed Amazon boot-chain partitions, or
wrapper images. The Echo 2nd Gen and Echo Dot 2nd Gen take an operator-supplied,
pinned Amonet ZIP with `--amonet-zip`; its digests live in
`release/amonet-pins.json`. The Echo Plus 2nd Gen (`lidar`) does not use a ZIP:
the installer builds Kaeru and Koboreru on the host from the unit's own `lk_a`
and `tee1` at the pinned Kaeru and Koboreru commits (`--build-lidar-chain`).
It supplies the signed 2019 preloader from the unit's own BOOT0 backup
when it matches the pinned digest. A unit is supported only when its BOOT0
holds the pinned 2019 preloader and its `lk_a` and `tee1` match a reviewed
donor; no such unit has been confirmed yet. If the unit's BOOT0 holds another
generation, for example the newer 2023 preloader, the owner must pass their own
2019 copy with `--lidar-preloader PATH`; LibreEcho does not host or link it, and
the 2023 build cannot take its place. The host build needs the
Arm GNU Toolchain 15.2.Rel1 (both `arm-none-linux-gnueabihf-` and
`arm-none-eabi-`), `git`, `make` and `python3` with `venv` and `pip`.
It checks the preloader against the pinned
SHA-256 `fb987ad9cd2af5e4d86e6476f1f154e555795d915d247a23110b80ed0363de45`
before any write, and never hosts the image. The stock `lk_a` and `tee1`
donors must match a reviewed digest in `release/lidar-donors.json`; an unknown
firmware build is refused before the chain is built or written. A unit already
running Kaeru skips `--build-lidar-chain` but still needs
`--accept-unaccepted-target`.

## Generate a release record

The private build host supplies the candidate and artifacts; only sanitized
output is copied into this repository or attached to a release:

```sh
python3 tools/prepare-release.py \
  --candidate /private/run/CURRENT.candidate \
  --artifact ota.tar \
  --artifact initial-install.tar \
  --release-id radar-puffin-vX.Y.Z \
  --product-commit <40-hex-commit> \
  --kernel-commit <40-hex-commit> \
  --tooling-commit <40-hex-commit> \
  --ui-commit <40-hex-commit> \
  --release-scope community-noncommercial \
  --output-dir /tmp/libreecho-release
```

Generate the SPDX 2.3 inventory from the same sanitized provenance, component,
and artifact records. The provenance release ID and scope must match and its
source commits replace the `provenance:<source>` versions before SPDX package IDs
are calculated:

```sh
python3 tools/prepare-sbom.py \
  --release-id radar-puffin-vX.Y.Z \
  --created <UTC-ISO-8601> \
  --release-scope community-noncommercial \
  --components release/components.json \
  --provenance /tmp/libreecho-release/radar-puffin-vX.Y.Z-provenance.json \
  --artifacts /tmp/libreecho-release/artifacts.json \
  --output /tmp/libreecho-release/radar-puffin-vX.Y.Z.spdx.json
```

Redistributed component records contain
exact or provenance-bound versions, SPDX license expressions, public download
locations, source offers, and required notices. `NOASSERTION` is accepted only
for non-redistributed dependencies or a separately documented good-faith
exception with an exact provenance and hash contract.

The command fails closed when the candidate is dirty, contains embedded vendor
files, identifies a device, or includes a component that is not cleared.
Artifact paths are used only to calculate hashes and are never written to the
output. Rename private run-generated artifacts to stable public-safe filenames
before invoking the generator; run IDs are rejected in public artifact names and
release metadata.

Do not use a generated per-run `manifest.json` as a public release manifest.
It contains host paths and operational fields by design.
