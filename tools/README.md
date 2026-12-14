# LibreEcho initial-install tool

`run-one-shot.sh` is the entry point. It downloads the release checksum
inventory and installer, verifies the installer before executing Python, and
then lets the Python installer download and verify the rest of the bundle.

`libreecho-install.py` is the Product-side mirror of the verified LibreEcho
initial-install orchestrator. It is a single standard-library Python file with a
checksum sidecar:

```text
tools/libreecho-install.py
tools/libreecho-install.py.sha256
```

## Supported targets

| Target | Product string | Boot-chain input | Accepted LK builds |
|---|---|---|---|
| `radar_puffin` (Echo 2nd Gen) | `RADAR` | `--amonet-zip` with `amonet-radar-v1.0.0.zip` | `59779ca-20220524_183401`, `63cb91b-20221007_072309`, `63cb91b-20221007_073612` |
| `biscuit` (Echo Dot 2nd Gen) | `BISCUIT` | `--amonet-zip` with `amonet-biscuit-v2.0.0.zip` | Any; `63cb91b-20221007_072309` uses its reviewed payload, other builds the default `fastbrick.img` |
| `lidar` (Echo Plus 2nd Gen, experimental) | `LIDAR` | `--build-lidar-chain` (builds from the unit's own donors) | Not applicable; the chain writer runs from BROM |

Lidar is experimental: `release/targets/lidar.json` keeps
`hardware_accepted: false` until the acceptance test passes on hardware. The
web installer hides it; the CLI takes it only with an explicit `--target lidar`
and `--accept-unaccepted-target` (and `--execute-hardware` for a real install).

The pinned ZIP size and digest plus the per-build payload digests are recorded
in `release/amonet-pins.json` and embedded in the installer as `AMONET_PINS`.
A test asserts the two never drift. Lidar has no ZIP pin: the installer
builds its chain on the host from the unit's own `lk_a`/`tee1` with
`--build-lidar-chain` (pinned fork commits in `LIDAR_CHAIN_SOURCES`). It
checks by file name and preloader digest, and the stock `lk_a`/`tee1`
donors must match `release/lidar-donors.json` (embedded as `LIDAR_DONORS`).
The host build needs the Arm GNU Toolchain 15.2.Rel1 (both
`arm-none-linux-gnueabihf-` and `arm-none-eabi-`), `git`, `make` and `python3`
with `venv` and `pip`; a missing program is refused before any clone.

Biscuit accepts any LK build. The reviewed build `63cb91b-20221007_072309` uses
its own payload. Any other build uses the archive's default `fastbrick.img`,
as upstream `fastbrick.sh` does. An empty LK build string still fails closed
before any write.

## What `one-shot` does

The installer starts from **stock fastboot** on the Echo and Echo Dot. There
is no BROM short and no k32 launcher. A stock Echo Plus 2nd Gen has no
fastboot: with `--build-lidar-chain` the installer stages the pinned amonet
BROM tools, backs up the chain, builds Kaeru and Koboreru from the unit's own
donors, then runs `modules/lidar_chain.py` from the host chain directory over
the MT8167 BROM and continues from Kaeru fastboot.

```text
verify/download the Product release
→ Lidar only, stock unit: stage the pinned amonet BROM tools,
     back up the boot chain and prove a restore,
     build Kaeru and Koboreru from the unit's own lk_a and tee1 (--build-lidar-chain)
     run modules/lidar_chain.py from the MT8167 BROM,
     require the final AMONET LIDAR CHAIN WRITTEN line,
     wait for Kaeru fastboot reporting product LIDAR
→ check the device's fastboot product against the release target
→ if the bootloader is locked:
     select the payload for the device's lk_build_desc
       (biscuit: default payload if the build has no reviewed mapping)
     extract and verify it from the pinned Amonet ZIP
     fastboot flash brick <payload>
→ wait for the unlocked fastboot device
→ validate the exact product and reviewed userdata geometry
→ format only userdata as ext4
→ flash the verified boot image to boot_a and boot_b
→ reboot and wait for ADB
→ collect read-only ADB bring-up diagnostics
→ verify slot-store readback hashes (mmcblk0p10/p11: boot_a_x/boot_b_x on the
  legacy Amonet chain, boot_a/boot_b on the pinned Kaeru chain; the fastboot
  geometry gate identifies which chain is present before any boot write)
→ stage and verify all five feature payloads in userdata via the root runner
→ v3 releases: assemble the payloads into the release's signed generation,
  verify it with the device's own `libreecho-generation verify`, and publish
  `update/current`
→ optional terminal first-boot setup (`--cli-setup`): write provision.json
→ reboot and wait for `/run/libreecho/startup-ready` (every service is up and
  the boot animation has finished)
→ otherwise forward the Web UI over ADB and open the first-boot setup page
```

### v3 generation

A v3 (`libreecho-ota-v3`) image mounts features only from a whole signed
generation under `/data/libreecho/generations/<transaction_id>` named by
`/data/libreecho/update/current`. Payloads left in the v2
`/data/libreecho/features` tree are never mounted: every feature reconciles as
missing, `startup-ready` is never written and the boot animation never ends.
The installer takes the signed `manifest`/`manifest.sig` from the verified
release OTA, refuses any staged payload, manifest or boot image that differs
from it, assembles the generation on the device (`.partial`, `COMPLETE`,
read-only modes, atomic rename), and publishes `current` only after the
device verifier accepts it. It never replaces a different `current` or runs
while a `pending` transaction exists. Continuation of a device that already has
staged features but no generation completes this step.

### First-boot setup in the terminal

With `--execute-hardware` on an interactive terminal the installer asks whether
to configure the device here or on the web setup page (`--cli-setup` /
`--web-setup` skip the question). The terminal flow asks the same questions as
the web installer (admin account, optional Wi-Fi, hostname, volume, wake word
and sensitivity, local-only processing, telemetry), plus the wake engine choice:
`executorch` (openWakeWord) or `microwakeword` (new setup default, TFLite
Micro). Both use `Alexa` and the selected sensitivity. Missing `wake_engine`
in legacy answers resolves to `executorch`; unknown explicit values are rejected.
The terminal flow applies the same validation,
and writes the same `libreecho-provision/1` document, bound to the exact release
and target, to `/data/libreecho/config/provision.json` (0600, atomic). Only the
salted `users_line` hash of the admin password leaves the host; passwords are
read without echo and never logged. A device that has already completed setup
is left untouched. The device applies the file on the next boot.

`expdb` is never erased. The Kaeru header there is the unlock proof, so the
installer leaves it intact.

### Unlock and the Amonet ZIP

- If `fastboot getvar unlock_status` reports `true`, no brick write is needed
  and `--amonet-zip` is not required. This does not apply to a stock Echo Plus
  2nd Gen, which has no fastboot and always needs `--build-lidar-chain`.
- If the device is locked, pass the pinned archive:

  ```sh
  ./run-one-shot.sh "$TAG" --amonet-zip ~/Downloads/amonet-biscuit-v2.0.0.zip \
    --fastboot-serial auto --slots both --execute-hardware
  ```

- The brick uses the packaged `fastboot` (x86_64 or i386, selected by host
  architecture and hash/size-pinned in `AMONET_HOST_TOOLS`) extracted from the
  pinned archive. The formatter and normal flashes keep using the system
  `fastboot`. An incompatible host architecture refuses before any extraction.
- The brick is recorded as `BRICK_SUBMITTED` before it is sent. If the outcome
  is unknown, or the run stops after the brick, the brick is never re-sent. Run
  `continue-one-shot` with the original `--fastboot-serial` to reconcile from
  device facts: it waits for a responsive, unlocked, product-matched fastboot,
  or a same-serial verified recovery that is asked once to reboot to the
  bootloader.
- The brick is sent once. A timeout, or any nonzero reply that is not a
  terminal refusal, is `unknown`; the installer never re-sends it automatically.
- Recovery is accepted only when the ADB device reports the target board,
  `ro.twrp.version` is set, the expdb partition is found through
  `/sys/class/block/*/uevent` (`PARTNAME=expdb`, exactly one match), and that
  partition holds the upstream LK header followed by the `kaeru` header at
  round8(512 + LK data size).
- A stock Lidar needs the target named explicitly (`--target lidar`), because
  there is no fastboot product to read before the chain install. The installer
  builds Kaeru and Koboreru from the unit's own `lk_a` and `tee1` after the
  backup, runs `modules/lidar_chain.py` from the host chain directory over the
  MT8167 BROM, and refuses to continue unless it prints
  `AMONET LIDAR CHAIN WRITTEN`. The writer writes Kaeru into `expdb`, Koboreru
  into `tee1`, and the signed 2019 preloader into BOOT0 area 1 with sector 0
  last; BOOT1 is never written.
- The Lidar chain check reads `expdb[0:16]` over the fastboot USB interface, so
  a Lidar one-shot needs `pyusb` on the host (`python-pyusb` on Arch,
  `python3-usb` on Debian). It refuses before any flash write when it is
  missing.
- A fresh `one-shot` never discards an existing installation. An unresolved
  brick marker, or a completed or partly completed installation, stops the run
  and points to `continue-one-shot`. Use a new `--install-id` for a separate
  installation.
- An explicit `--target` is threaded through the post-brick handoff and identity
  check. It never stands in for an unreadable product; on a stock Echo Plus 2nd
  Gen it names the model before fastboot exists, and the device is still checked
  for `LIDAR` once Kaeru comes up.

- The archive's SHA-256 and size must match the pin for the selected target.
  The payload's size and SHA-256 must match the pinned entry selected for the
  device's `lk_build_desc`: the exact build's entry, or on `biscuit` the
  default payload for a build without one. An empty `lk_build_desc`, or an
  unlisted build on `radar_puffin`, stops before the brick write, as does any
  size or digest mismatch.
- `eMMC-RO` and `Device mismatch` in the brick output are hard stops. The
  installer does not retry them.

The Amonet ZIPs are community artifacts. LibreEcho does not redistribute them;
you supply the exact file. The Echo Plus 2nd Gen takes no ZIP: the installer
builds Kaeru and Koboreru from the unit's own `lk_a` and `tee1` at the pinned
Kaeru and Koboreru commits and takes the signed 2019 preloader from your own
BOOT0 backup when it matches the pinned digest. A unit is supported only when
its BOOT0 holds the pinned 2019 preloader and its `lk_a` and `tee1` match a
reviewed donor; no such unit has been confirmed yet. The installer checks the
preloader against SHA-256
`fb987ad9cd2af5e4d86e6476f1f154e555795d915d247a23110b80ed0363de45`
and never downloads or hosts it.

## Host requirements

```text
bash, adb, fastboot, executable mke2fs, executable dumpe2fs, staged tool probes
```

On Debian/Ubuntu:

```sh
sudo apt-get update
sudo apt-get install adb fastboot e2fsprogs
```

`--install-host-deps` installs only `e2fsprogs`; it does **not** install `adb`
or `fastboot`. Check the full tool set with:

```sh
command -v adb fastboot mke2fs dumpe2fs
```

The installer stages private copies of `fastboot`, `mke2fs`, and `dumpe2fs`
under the cache directory. It builds userdata with the reviewed ext4 feature
set, converts it to Android sparse format, validates the sparse header and the
exact expanded geometry, and flashes only `userdata`. If an image helper is
absent, the installer stops before device access with the repair command.

## User command

Use the public wrapper with an explicit **published stable** tag. It downloads
only the checksum file and installer bootstrap, verifies the bootstrap, and
hands control to the Python installer. The Python installer downloads and
verifies the complete release bundle, including `initial-install.tar` and the
five feature payloads and manifests.

```bash
TAG=radar-puffin-vX.Y.Z  # replace with the published stable tag you selected
curl -fL -o run-one-shot.sh "https://github.com/aslater3/LibreEcho/releases/download/${TAG}/libreecho-${TAG}-run-one-shot.sh"
chmod +x run-one-shot.sh
./run-one-shot.sh "$TAG" --fastboot-serial auto --slots both --execute-hardware
```

Development and nightly tags are for maintainer-controlled test hardware only.
Do not shorten, rename, or mix asset files from another release.

`install` is only the host-side preparation and checkpoint action and does not
touch hardware. Use `one-shot` for the installation itself.

## Resuming

With the same immutable release tag (never `latest`), the original device
serial, slot choice, cache/state roots, and install ID:

```bash
./run-one-shot.sh "$TAG" --continue --fastboot-serial "$SERIAL" \
  --slots both --local-port 18081 --execute-hardware
```

`--continue` must immediately follow the tag. The wrapper takes the board from
the saved installation (or an ADB/recovery device matching the explicitly
requested `--fastboot-serial`), so a device sitting
in TWRP needs no `--target`. `FEATURES_STAGED` and
`WEBUI_FORWARDED` continuation revalidates the cached release, both selected
boot slots, and every installed payload/manifest pair, then restores the setup
forward. It does not stage files again, reboot, reformat, or reflash. Choose
another local port when the original is occupied. A changed device, slot
selection, bundle, installed hash, or outstanding staging marker fails closed.

`BOOT_WRITTEN` can continue once the device is online in ADB, without
reflashing. The first boot after the flash can be slow, so the installer waits at
least 300 seconds for ADB there (longer if `--adb-timeout` is larger). If it
still times out, the error prints the exact `--continue` command to run once
`adb devices` lists the Echo. `FASTBOOT_READY` can complete the boot writes without formatting
userdata again when the original successful format is recorded. Do not guess a
phase or edit state to force it. Concurrent one-shot and continuation runs share
the same cache lock.

If an older run stopped after ADB readback but before the userdata-format fix,
`continue-one-shot` refuses to guess. Pass `--repair-userdata` to reboot the
exact ADB device into fastboot, validate it, format only userdata, reboot,
recollect diagnostics, verify boot readback, and continue feature staging:

```bash
python3 "libreecho-${TAG}-installer.py" continue-one-shot \
  --release-tag "$TAG" \
  --fastboot-serial "$SERIAL" \
  --slots both \
  --repair-userdata \
  --execute-hardware
```

Every run leaves its log in `./libreecho-installer.log` unless `--log-file PATH`
is supplied. Do not rerun `one-shot` after the boot slots have been written
unless a fresh install is explicitly intended.

If any installer operation fails, it performs a best-effort evidence pass before
reporting the original error. It records host identity and USB/serial state,
fastboot device inventory and `getvar all`, ADB device inventory and read-only
device state, and the brick log. The installer packages the evidence and the
final log into:

```text
./libreecho-installer-evidence.tar.gz
```

The archive is mode `0600`. Missing or unresponsive transports are recorded as
collection failures inside the archive; they do not hide or replace the original
installation error.

## Safety boundary

This is a controlled hardware-test tool. A successful checksum, build, or
release publication does not establish hardware acceptance. Preserve the release
identity, the brick log, fastboot and ADB output, readback hashes, runtime
checks, and UART evidence separately under the project evidence directory.

## Userdata allocation contract (0.14)

The formatter fixes the ext4 block size at 4096 bytes and runs the staged
`dumpe2fs` in the C locale. It checks complete per-group free-block lists against
the filesystem and group free counts before emitting Android sparse data.
Filesystem-wide `Free blocks:` is a count, never a block address.

Android `DONT_CARE` chunks cover only blocks ext4 marks free. Every allocated
block, including zeroed inode tables, bitmaps and journal blocks, is emitted as
`RAW`. No host filesystem hole support is required. The programmed-data limit
is 64 MiB for Radar and Biscuit and 256 MiB for Lidar, whose ~5 GiB userdata
allocates more than 64 MiB in inode tables and journal alone. Product identity
checks and the exact two-layout allowlist are retained for Radar and Biscuit;
Lidar accepts the live GPT userdata size inside the shared bounds.
This initialisation is not a secure erase of unallocated old data.

The corresponding Platform image must accept 2,137,088 and 2,153,472 sectors for
userdata during init, feature staging, updater validation and boot control.
Publish a fresh immutable installer and rebuilt Platform/boot image together;
changing only the installer cannot fix an older image's runtime guards.

## Radar kaeru-chain migration (old-chain conversions)

Devices installed before the radar-specific LK existed still run the old
biscuit/k32 boot chain (`fastboot getvar product` reports `BISCUIT` on a
radar_puffin). [`radar-kaeru-migration/`](./radar-kaeru-migration/README.md)
holds `migrate.sh`, which converts that chain to the current kaeru-based radar
amonet chain in place and converts the `_x` GPT to the plain kaeru layout
(units on the Kaeru chain with the `_x` table, which current one-shot refuses
before writing and older one-shot failed with `boot_a_x readback hash mismatch`:
run `migrate.sh -s SERIAL --gpt-fix --dry-run`, then `--gpt-fix --verify`; this
GPT step also covers an Echo Dot already on the Kaeru chain, the chain
migration is Echo 2nd Gen only):
gated writes only (chain identity, `_x` geometry),
SHA-pinned payloads, full-partition backups and readback verification, and a
shareable per-run support log. See its README for the exact run order and what
to share with support if a run aborts.

## Echo Gen 2 pogo-pin plug (v6, keyed)

[`libreecho-echo-gen2-pogo-plug-v6.zip`](./libreecho-echo-gen2-pogo-plug-v6.zip)
contains the printable pogo-pin plug for the Echo 2nd Gen base contacts: STLs
for 0.80 to 1.20 mm bores, a bore coupon, the OpenSCAD source and a README.
With pogo pins, installation only requires removing the outer cover on the
base; the device does not need to be taken apart and nothing is shorted. A
ready-made LibreEcho pogo-pin adapter will be on sale soon. To solder a USB
cable instead, follow the
[Echo Gen 2 disassembly guide](../docs/disassembly/echo-gen-2/README.md).
The [installation guide](../docs/install/README.md#2-connect-the-device) gives
the fastboot entry sequence.

The plug is keyed. An arm runs from the plug to the nearest edge of the base
and a lip hangs over that edge, so the plug only seats one way round. Print it
in a rigid material (PLA or PETG), not TPU.

Pin-out, looking at the wiring side of the seated plug:

![Pin-out of the v6 pogo plug](../docs/install/assets/echo-gen2-pogo-plug-v6-pinout.svg)

| Position | Signal | Board pad | USB cable wire |
|---|---|---|---|
| Row nearer the edge of the base, pin nearest the key arm | GND | TP13 | black |
| Same row, middle pin | D− | TP14 | white |
| Same row, pin furthest from the key arm | D+ | TP15 | green |
| Row nearer the centre of the Echo, all three | not used | TP17, TP19, TP22 | none |

- Connect only D+, D− and GND. Leave the cable's red 5 V wire unconnected; the
  Echo runs from its own power adapter.
- Connect nothing to the other three contacts. One of them is reported to
  carry the 15 V supply rail; which one has not been measured.
- The order along the USB row is read from the
  [AMP board photo](../docs/install/assets/usb-dplus-dminus-gnd.jpg) and has
  not been measured on a device. Before first use, check with a multimeter
  that the pin nearest the key arm is ground.
- The fit was checked with a PLA print on one Echo 2nd Gen. A USB connection
  through a v6 print has not been tested yet.

The earlier carrier,
[`libreecho-echo-gen2-pogo-plug-v5.zip`](./libreecho-echo-gen2-pogo-plug-v5.zip)
and the loose `echo_gen2_pogo_*.stl` files, has the same insert but no key: it
fits either way round, and the wrong way round puts the USB wires on the other
three contacts. Use v6 for new prints.
