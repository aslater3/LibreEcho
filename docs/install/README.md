# LibreEcho installation guide

> For Amazon Echo 2nd generation (`radar_puffin`, MT8163), Echo Dot 2nd
> generation (`biscuit`) and Echo Plus 2nd generation (`lidar`, MT8167).
> **No shorting is needed.** The Echo 2nd Gen and Echo Dot use USB fastboot on
> the stock device: reach the USB pins on the bottom of the Echo, or use the
> Dot's own micro-USB port, then enter fastboot. A stock Echo Plus 2nd Gen has
> no fastboot; the installer starts it in the MT8167 boot ROM (BROM) and builds
> the chain from the unit's own donors first. Which button you hold while
> plugging in depends on the bootloader: **Action** on a stock device,
> **Volume Down (−)** on an Echo or Echo Dot that is already unlocked (Kaeru).
> See [Which button to hold](#which-button-to-hold).
>
> **Echo Plus 2nd Gen (`lidar`) is experimental.** The target descriptor sets
> `hardware_accepted: false` until the acceptance test passes on hardware, so
> no stable release includes it and the web installer hides it. Install it only
> from the CLI with an explicit `--target lidar`, on a unit you can replace.
> Lidar differences are collected in [lidar.md](lidar.md).

## Safety first

- Unplug the Echo's power adapter before you connect, move, or remove the USB
  pins, and before opening anything. Never probe a powered board. Plugging or
  unplugging the USB cable at the **computer** end is safe at any time; it
  leaves the pins on the Echo untouched.
- Do not short any pad or component. The installer does not need it.
- Keep the USB connection on the approved data cable. Do not connect a TTL UART
  adapter to the USB pads.
- Use a data-capable USB cable and a direct port without a hub.
- Stop and keep the installer log if the device behaves unexpectedly.

## Supported targets

| Device | Target | Boot-chain input | Accepted LK build |
|---|---|---|---|
| Echo 2nd Gen | `radar_puffin` | `--amonet-zip` with `amonet-radar-v1.0.0.zip` | `59779ca-20220524_183401`, `63cb91b-20221007_072309`, `63cb91b-20221007_073612` |
| Echo Dot 2nd Gen | `biscuit` | `--amonet-zip` with `amonet-biscuit-v2.0.0.zip` | Any; `63cb91b-20221007_072309` uses its reviewed payload, other builds the default `fastbrick.img` |
| Echo Plus 2nd Gen (experimental) | `lidar` | `--build-lidar-chain` (builds from the unit's own donors) | Not applicable; the chain writer runs from BROM |

Biscuit accepts any LK build the device reports. The reviewed build
`63cb91b-20221007_072309` uses its own payload; any other build uses the
archive's default `fastbrick.img`. If the device reports no LK build (an empty
`lk_build_desc`), the installer stops before any write. The Echo 2nd Gen
accepts only the builds listed in its row.

### Echo Plus 2nd Gen (`lidar`, experimental)

> **Experimental.** The target descriptor sets `hardware_accepted: false`, so
> stable publication excludes it and the web installer hides it. The boot-chain
> preparation for a stock unit has passed host tests only. Install from the CLI
> with an explicit `--target lidar`, on a unit you can replace.

The Echo Plus 2nd Gen does not use an Amonet ZIP, and no stock Lidar boots to
fastboot: the MT8167 BROM flow converts the chain first. The installer can
build the chain itself from the unit's own `lk_a` and `tee1` readbacks, at the
pinned Kaeru and Koboreru commits. Pass `--build-lidar-chain`; the installer
backs up the boot chain, proves a restore, then builds into a host directory
under the state root:

- `lidar-kaeru.bin`, Kaeru built from the unit's `lk_a`;
- `tee-payload.bin`, Koboreru built from the unit's `tee1`;
- `preloader.img`, the signed 2019 preloader for boot area 1;
- the amonet `modules/` and `brom-payload/` tree that runs the BROM flow.

The build needs the Arm GNU Toolchain 15.2.Rel1 for x86_64 (both
`arm-none-linux-gnueabihf-` and `arm-none-eabi-` on `PATH`), `git`, `make` and
`python3` with `venv` and `pip`. The installer refuses before cloning anything
when one is missing and names it. The source commits are pinned in the
installer; the donors are checked against the reviewed digests before either
image is built.

Use the 2019 preloader already in the unit's BOOT0. The installer takes it
from your backup when it matches the pinned digest. A unit is supported only
when its BOOT0 holds the pinned 2019 preloader and its `lk_a` and `tee1` match
a reviewed donor; no such unit has been confirmed yet.
If the unit's BOOT0 holds another preloader generation, the installer refuses
unless you pass `--lidar-preloader PATH` with your own copy of the pinned 2019
preloader. You supply that file yourself: LibreEcho does not provide it, and
these docs do not say where to get it. The installer checks the file against the
pinned SHA-256 before anything else runs, and logs only its digest. The 2023
build cannot take its place: it enforces RPMB anti-rollback, and the chain only
writes the 2019 preloader. Writing any other preloader generation can brick the
chain against RPMB.

The development unit shipped with the 2023 preloader and was converted to the
2019 build through a reference kit. That one run is the only hardware evidence
for the conversion so far; the port plan records it under "Preloader route
decision" (tracked in [issue #394](https://github.com/aslater3/LibreEcho/issues/394)).

Build on the host during the install:

```sh
./run-one-shot.sh "$TAG" --target lidar \
  --build-lidar-chain \
  --accept-unaccepted-target \
  --fastboot-serial auto --slots both --execute-hardware
```

The installer checks that each chain file is a non-empty regular file, checks
the preloader digest, asks you to put the unit in BROM, runs the chain writer,
requires its final `AMONET LIDAR CHAIN WRITTEN` line, and
then waits for Kaeru fastboot to report product `LIDAR`. A unit that already
runs the Kaeru chain skips `--build-lidar-chain` but still needs
`--accept-unaccepted-target`. Where Lidar differs from the other targets,
[lidar.md](lidar.md) has the detail.

## Equipment

### Required

- Data-capable USB cable
- **Echo 2nd Gen and Echo Plus 2nd Gen:** a way to reach the USB pins on the
  bottom: a pogo-pin adapter, or a USB cable soldered to the pads (see
  [Connect the device](#2-connect-the-device))
- `adb` and `fastboot` (Debian/Ubuntu packages: `adb` and `fastboot`)
- `bash`, `curl`, and Python 3
- `mke2fs` and `dumpe2fs` (both from `e2fsprogs`)
- The published **initial-install bundle** for the target and its matching
  SHA-256 file
- **Only if the device is locked:** the pinned Amonet ZIP for your target (see
  [Run the installer](#3-run-the-installer)). LibreEcho does not redistribute
  it.
- **Only for a stock Echo Plus 2nd Gen:** the chain is built on the host from
  the unit's own donors (see [Run the installer](#3-run-the-installer));
  LibreEcho does not redistribute its images.

On Debian/Ubuntu, install the host tools before starting the installer:

```sh
sudo apt-get update
sudo apt-get install adb fastboot e2fsprogs
```

`--install-host-deps` can install only the filesystem-image helpers; it does
**not** install `adb` or `fastboot`. Confirm they are available with
`command -v adb fastboot mke2fs dumpe2fs`.

### Optional: Linux host tools in rootless Podman

Use the [rootless Podman guide](podman.md) for containerized host tools.
The native procedure below is unchanged.

## Already running LibreEcho?

- **0.14.x:** you do not need this guide. Update over the air from the web UI:
  **System › System update › Check for updates**, then **Install update**, then
  **Reboot**.
- **0.13.x:** reinstall with this guide. The 0.13 updater cannot install the
  signed OTA v3 packages that 0.14 uses, so update checks report
  `downloaded_package_invalid` and the device stays on 0.13. The installer
  formats userdata: settings, Wi-Fi credentials, accounts and pairings are not
  kept, and you run setup again after the first boot. From 0.14 on, updates
  install from the web UI.
- **Echo 2nd Gen on the old boot chain:** if `fastboot getvar product` reports
  `BISCUIT` on an Echo 2nd Gen, or the installer fails with
  `boot_a_x readback hash mismatch`, run the
  [Kaeru migration](#echo-2nd-gen-on-the-old-boot-chain-kaeru-migration) first.
  An Echo Dot that stops with `runs the Kaeru chain ... legacy _x partition
  table` or `boot_a_x readback hash mismatch` needs only the kit's `--gpt-fix`;
  see [`boot_a_x readback hash mismatch`](#boot_a_x-readback-hash-mismatch).
- **A previous install that did not finish:** see
  [Reinstalling over an existing installation](#reinstalling-over-an-existing-installation).
- **Going back to Amazon's Fire OS:** see
  [Going back to stock Fire OS](restore-stock.md).

## 1. Download and verify the release

Copy and paste these commands. `latest` resolves to the current published stable
release, and the wrapper verifies and runs the immutable installer:

```sh
TAG=latest
curl -fL -o run-one-shot.sh "https://raw.githubusercontent.com/aslater3/LibreEcho/main/tools/run-one-shot.sh"
chmod +x run-one-shot.sh
```

To deliberately install a development or nightly build, replace `latest` with
that build's complete immutable `radar-puffin-build-*` or
`radar-puffin-nightly-*` tag. Use these only on maintainer-controlled test
hardware.

The wrapper resolves `latest` through GitHub's public release API, rejects draft
and prerelease results, and passes the resolved immutable tag to the installer.
It verifies the installer checksum using public GitHub download URLs and does
not require a GitHub account or token. Do not rename or mix asset files from
another release.

## 2. Connect the device

### Echo 2nd Gen (`radar_puffin`)

The Echo 2nd Gen has no external USB port. The installer reaches it through the
USB pins on the bottom of the device, then works over fastboot. Nothing needs
to be shorted.

**Reach the USB pins.** Choose one method:

- **Pogo pins (no soldering).** Remove only the outer cover on the base to
  expose the 2 × 3 gold contacts. You do not need to take the device apart.
  Seat the pogo-pin adapter on the contacts. A ready-made LibreEcho pogo-pin
  adapter will be on sale soon. Until then, a printable keyed plug is in
  [`tools/libreecho-echo-gen2-pogo-plug-v6.zip`](../../tools/libreecho-echo-gen2-pogo-plug-v6.zip);
  the [tools README](../../tools/README.md#echo-gen-2-pogo-pin-plug-v6-keyed)
  gives its pin-out. Only the row of contacts nearer the edge of the base is
  used: TP15 (D+), TP14 (D−) and TP13
  (GND), the same pads as the soldered method below
  ([pad photo](assets/usb-dplus-dminus-gnd.jpg)). Connect nothing to the
  other three (TP17, TP19 and TP22).
  The adapter must stay on the contacts without being held: secure it with a
  clamp or band before you power on. A hand-held adapter shifts during the
  install and setup, and the computer then loses the device.
- **Soldered USB cable.** Follow the
  [Echo Gen 2 disassembly guide](../disassembly/echo-gen-2/README.md) and solder
  a USB cable to the AMP-board pads TP15 (D+), TP14 (D−) and TP13 (GND):

  ![USB D+, D− and GND pads on the AMP board](assets/usb-dplus-dminus-gnd.jpg)

  Connect only D+, D− and GND. Leave the cable's 5 V wire unconnected; the Echo
  runs from its own power adapter.

**Enter fastboot.**

1. Unplug the Echo's power adapter.
2. Connect the USB pins to the computer.
3. Press and hold the fastboot button for your device (see
   [Which button to hold](#which-button-to-hold)) and plug the power adapter in
   while still holding it: **Action** on a stock Echo, **Volume Down (−)** on
   an Echo that has already been unlocked.
4. Check that the computer sees the device in fastboot:

   ```sh
   fastboot devices
   fastboot getvar product
   ```

   Release the button once the device is listed. `product` should report
   `RADAR`. If nothing is listed, unplug the power, check the pins, and repeat
   the sequence with the other button.

   If the device is still not listed, leave the pins seated but unplug the USB
   cable at the computer end, then repeat steps 1 and 3. While still holding
   the button, plug the cable into the computer, and check again.

### Echo Dot 2nd Gen (`biscuit`, experimental)

The Dot does not need to be opened. Its micro-USB port carries both power and
data, so one data-capable micro-USB cable to the computer is all you need.
Nothing needs to be shorted.

**Enter fastboot.**

1. Unplug the Dot's micro-USB cable.
2. Press and hold the fastboot button for your device (see
   [Which button to hold](#which-button-to-hold)) and plug the micro-USB cable
   from the computer in while still holding it: **Action** on a stock Dot,
   **Volume Down (−)** on a Dot that has already been unlocked.
3. Check that the computer sees the device in fastboot:

   ```sh
   fastboot devices
   fastboot getvar product
   ```

   Release the button once the device is listed. `product` should report
   `BISCUIT`. If nothing is listed, unplug the cable, try another data-capable
   cable or a USB port directly on the computer, and repeat the sequence with
   the other button.

A Dot that already runs LibreEcho can also start from ADB (`adb devices`); the
installer moves it to fastboot itself.

### Echo Plus 2nd Gen (`lidar`)

The Echo Plus 2nd Gen has no external USB port. You reach the USB pads on the
base board, the same way as on the Echo 2nd Gen above. A stock unit has no
fastboot: the stock MT8167 bootloader does not provide it, so a fresh install
starts in the boot ROM (BROM) instead and the installer drives every stage
from there.

**Enter BROM.**

1. Unplug the Echo's power adapter.
2. Connect the USB pads to the computer.
3. Press and hold the **Action** button and plug the power adapter in while
   still holding it.
4. Check that the computer sees the MediaTek BROM USB device:

   ```sh
   lsusb
   ```

   A unit in BROM enumerates as `0e8d:0003`; a normal boot enumerates
   `0e8d:2000` instead. If nothing is listed, unplug the power, re-seat the
   pins or cable, and repeat. Do not probe a powered board.

Release the button once the device is listed. After the chain install, hold
the **Action** button at power-on to reach Kaeru fastboot, where `fastboot
getvar product` answers `LIDAR`.

### Which button to hold

The button that opens fastboot depends on which bootloader the device has.

| Device state | Hold while powering on | Result |
|---|---|---|
| Echo or Echo Dot, stock (never unlocked) | **Action** | Fastboot |
| Echo or Echo Dot, unlocked with Kaeru (any device that has run LibreEcho, including every 0.13 → 0.14 reinstall) | **Volume Down (−)** only | Fastboot |
| Echo or Echo Dot, unlocked with Kaeru | **Volume Up (+)** only | Recovery |
| Echo or Echo Dot, unlocked with Kaeru | Volume Up and Volume Down together | Normal boot (ignored) |
| Echo Plus 2nd Gen, stock | **Action** | MT8167 BROM |
| Echo Plus 2nd Gen, after the chain install | **Action** | Kaeru fastboot |

On an unlocked Echo or Echo Dot, holding **Action** does nothing and the device
boots normally. Hold **only** Volume Down; holding both volume buttons cancels
the request. If you are unsure which state the device is in, try Volume Down
first, then Action.

Once the device is listed, `fastboot oem kaeru-version` answers on an unlocked
device and fails on a stock one, and `fastboot getvar boot-reason` reports
`Volume Keys` when the button was what selected fastboot.

### All models

The installer reads the device's fastboot product to confirm the target.

**Only if the device is locked**, download the matching Amonet ZIP and keep it
unmodified. The installer checks its size and SHA-256, and extracts only the
payload for the device's LK build. A stock Echo Plus 2nd Gen has no fastboot
and does not use a ZIP: its chain is built on the host as described below, and
the installer runs that chain's BROM flow instead of a fastbrick write.

### Echo 2nd Gen on the old boot chain (Kaeru migration)

Some Echo 2nd Gen units installed with early LibreEcho tools still run the old
biscuit/k32 boot chain, or run the current Kaeru chain on the old `_x`
partition layout. The installer cannot convert them by itself. Signs:

- `fastboot getvar product` reports `BISCUIT` on an Echo 2nd Gen, and the
  installer warns `boot-chain identity differs from board`;
- the installer fails with `boot_a_x readback hash mismatch`;
- `adb shell grep PARTNAME /sys/class/block/mmcblk0p10/uevent` shows
  `boot_a_x`.

Use the migration kit in
[`tools/radar-kaeru-migration`](../../tools/radar-kaeru-migration/README.md),
with LibreEcho running and ADB connected. Always run `--dry-run` first: it
checks the device and saves backups without writing anything.

```sh
./migrate.sh -s SERIAL --dry-run   # checks + backups, no writes
./migrate.sh -s SERIAL --verify    # converts chain + table, reboots itself to fastboot, expects product=RADAR
```

If an older copy of the kit already moved the unit to Kaeru but left the `_x`
partition table, convert only the table, then reinstall:

```sh
./migrate.sh -s SERIAL --gpt-fix --dry-run
./migrate.sh -s SERIAL --gpt-fix --verify   # reboots itself to fastboot
./run-one-shot.sh "$TAG" --reinstall --target radar_puffin --install-id <new-name> --fastboot-serial SERIAL --execute-hardware
```

The kit reboots the unit itself and leaves it in fastboot. Never use
`adb reboot` or `adb reboot bootloader` on the old system between the kit and
the reinstall: on old images that can overwrite the new boot chain (#325).

The kit refuses anything outside the documented Echo 2nd Gen layout. Every run
writes a log under `logs/` and a `migration.jsonl`; share both if something goes
wrong. Echo Dot and Echo 2nd Gen units already on the plain Kaeru layout do not
need the kit. An Echo Dot on the Kaeru chain with the old `_x` table needs only
`--gpt-fix`; see
[`boot_a_x readback hash mismatch`](#boot_a_x-readback-hash-mismatch). Never
run the full migration on an Echo Dot; the kit refuses it.

## 3. Run the installer

```sh
./run-one-shot.sh "$TAG" --fastboot-serial auto --slots both --execute-hardware
```

If the device is locked, add the Amonet ZIP:

```sh
./run-one-shot.sh "$TAG" --amonet-zip ~/Downloads/amonet-biscuit-v2.0.0.zip \
  --fastboot-serial auto --slots both --execute-hardware
```

If the target is a stock Echo Plus 2nd Gen, add the chain build option and the
explicit target:

```sh
./run-one-shot.sh "$TAG" --target lidar \
  --build-lidar-chain \
  --accept-unaccepted-target \
  --fastboot-serial auto --slots both --execute-hardware
```

`$TAG` must be a product-wide `radar-puffin-*` release tag: `radar-puffin-v*`,
`radar-puffin-build-*` or `radar-puffin-nightly-*`. The Lidar assets are named
`libreecho-lidar-*`. On a stock unit the installer checks the chain directory,
runs its chain writer from the MT8167 BROM (it writes Kaeru into `expdb`,
Koboreru into `tee1`, and the signed 2019 preloader into BOOT0 area 1, sector 0
last; BOOT1 is never written), requires the final `AMONET LIDAR CHAIN WRITTEN`
line, waits for Kaeru fastboot to report product `LIDAR`, and then flashes
LibreEcho into both boot slots and userdata. A unit already on the Kaeru chain
starts in fastboot and skips the chain steps.

The installer:

1. Verifies the release and the installer checksum.
2. Reads the fastboot product and checks it against the release target.
3. If the bootloader is unlocked, skips the unlock step. If it is locked,
   selects the payload for the device's `lk_build_desc` (on the Echo Dot, the
   default payload when the build has no reviewed mapping), verifies it, and
   sends it with `fastboot flash brick`. On a stock Echo Plus 2nd Gen there is
   no fastboot yet: the installer backs up the boot chain, builds the chain
   from the unit's own donors with `--build-lidar-chain`, runs its writer over
   the MT8167 BROM,
   checks for the final `AMONET LIDAR CHAIN WRITTEN` line, and waits for Kaeru
   fastboot to report `LIDAR`.
4. Formats userdata, flashes both verified boot slots, reboots, and waits for
   ADB.
5. Verifies boot readback, stages the feature payloads, and creates the
   temporary setup forward.

`--slots both` is intentional: it writes and verifies both boot slots. Do not
substitute a raw boot image, OTA archive, or manually selected partition.

The installer does not erase `expdb`. The Kaeru unlock proof there is left
intact.

Never run the installer on a device whose product does not match the release
target. Use the device's own fastboot product; do not pass `--target` to
override a mismatch. The one exception is a stock Echo Plus 2nd Gen, which has
no fastboot identity until the chain is installed; there `--target lidar` names
the model the release is for.

## 4. Watch the output

Keep the terminal open. The installer prints each stage and writes a log to
`./libreecho-installer.log`. If a stage fails, do not retry with a different
image or partition until you understand the error. Preserve the log and the exact
error text.

## Recovering from a forwarding failure

Do not restart the fresh `one-shot` flow after boot slots have been written.
Set `TAG` to the exact resolved tag from the original log (not `latest`), and
`SERIAL` to that device's original serial. Keep the original cache and state
roots, install ID, and slot selection. For example, after all payloads were
staged but local port 18080 was unavailable:

```sh
./run-one-shot.sh "$TAG" --continue --fastboot-serial "$SERIAL" \
  --slots both --local-port 18081 --execute-hardware
```

Continuation from `FEATURES_STAGED` or `WEBUI_FORWARDED` verifies the cached
inputs, boot-slot readback, and all installed payloads and manifests before
forwarding. It performs no format, flash, reboot, or payload replacement in
those states. Open the URL printed by the successful continuation. A missing
device, changed hash, or incomplete staging marker stops the operation rather
than guessing. Keep the failure log; never edit phase or format markers to
bypass a refusal.

## Reinstalling over an existing installation

`--continue` only resumes the release recorded in the saved state. To install
again — for example after a failed first install was fixed in a newer release
(LibreEcho #257), or to start over — use `--reinstall`:

```sh
./run-one-shot.sh "$TAG" --reinstall --execute-hardware
```

`--reinstall` **erases userdata** (settings, Wi-Fi, setup, installed features)
and rewrites both boot slots. It asks you to type `ERASE` first (`--yes` skips
the prompt for scripted runs). It:

- reads the target from the saved state, and moves a device running LibreEcho
  into fastboot over ADB itself, so no button sequence is needed;
- only runs on a device that is already unlocked, and never sends the brick or
  repeats the unlock;
- refuses a device other than the one bound to the install ID, and refuses
  state with an unresolved brick step (`continue-one-shot` resolves those);
- keeps the old state as `state.json.before-reinstall-<time>` next to the new
  one instead of deleting it.

## 5. First boot and setup

1. The installer has rebooted the device and waited for ADB. Do not touch the
   device or move the pins while it is powered.
2. Verify the temporary ADB connection and forward:

   ```sh
   adb wait-for-device
   adb get-state
   adb forward --list | grep 'tcp:18080'
   ```

3. Before Wi-Fi setup, open the installer's forwarded setup page:

   ```text
   http://127.0.0.1:18080/setup.html
   ```

   If the browser did not open automatically, enter that URL manually while the
   USB forward is active.

   If setup asks you to reboot, for example after **Accept device firmware**
   when it reports *Unrecognised Wi-Fi firmware detected*, use the setup
   page's **Reboot now** button or run `adb reboot`. The USB forward lives on
   your computer and is lost when the Echo restarts. Keep the installer window
   open: it stays attached until setup is finished, waits for the same Echo to
   come back, restores the forward, and reopens the setup page by itself.

   If you already closed the installer, reconnect with the same command you
   installed with, using `reconnect` instead of `one-shot`:

   ```sh
   python3 "libreecho-${TAG}-installer.py" reconnect
   ```

   Or restore the forward by hand (add `-s <serial>` from `adb devices -l` to
   both commands if more than one Android device is connected):

   ```sh
   adb wait-for-device
   adb forward tcp:18080 tcp:8080
   ```

   Then open `http://127.0.0.1:18080/setup.html` again. If `adb devices` does
   not list the Echo after a reboot, unplug the USB cable at the computer end,
   wait until the Echo has finished booting, plug the cable back in, and run
   `reconnect` again. If the board does not come back within a few minutes,
   disconnect and reconnect power without touching the pins, then reconnect as
   above.
4. Complete the account and setup wizard. After Wi-Fi is applied, disconnect
   power before reconnecting any cables. Reconnect only while unpowered, then
   power on again.
5. On the normal LAN, open the advertised control-centre address:

   ```text
   http://libreecho.local:8080/
   ```

   If mDNS is unavailable, use the IP address assigned by your router:
   `http://<device-ip>:8080/`.
6. Verify that `libreecho.local` resolves and that the control centre remains
   reachable after reconnecting to the normal LAN.
7. Test the features listed for the release.

The first-run setup creates the local administrator account and stores Wi-Fi
credentials on the device. The installer does not invent, print, or upload those
credentials. A factory reset later removes the account, setup marker, Wi-Fi
profiles, and other mutable configuration, then reboots to this first-run state.

## Troubleshooting

### The device is not detected

- Confirm the USB cable is data-capable and connected directly, not through a
  hub.
- Run `adb devices` and `fastboot devices`. If neither shows the device, try
  another cable or port.
- Echo 2nd Gen: unplug the power adapter, re-seat the pogo pins (or check the
  soldered D+, D− and GND joints), then repeat the **Enter fastboot** sequence
  under [Connect the device](#2-connect-the-device). Do not short anything to
  force a different boot mode.
- Echo 2nd Gen: if the device only appears once it is already in fastboot or
  booted, connect the USB cable at the computer end after power-on instead of
  before (see the **Enter fastboot** steps and
  [First boot and setup](#5-first-boot-and-setup)). Keep the pins seated
  throughout.
- A device that has already run LibreEcho ignores the **Action** button at
  power-on. Hold **Volume Down (−)** on its own instead; see
  [Which button to hold](#which-button-to-hold).

### Windows with WSL: ADB is lost after the first boot

A native Linux host is the tested setup. Under WSL2 with `usbipd-win`, the
installer can stop after the boot slots are written:

```text
ERROR: timed out waiting for ADB after the first boot.
The boot image is already written (phase BOOT_WRITTEN)...
```

The Echo changes USB identity several times during an install (fastboot,
preloader, recovery, then LibreEcho). Each change is a new USB device to
Windows, so a usbipd attachment can drop before LibreEcho's ADB comes up. The
installed image is fine. **Do not reflash or reinstall.**

1. Let the device finish booting with Windows keeping the USB device (do not
   attach it to WSL). Confirm Windows `adb devices` lists it.
2. Make that connection reachable from the WSL installer. For example, point
   WSL's `adb` at the Windows ADB server rather than attaching the device to
   WSL.
3. Resume with the same tag, serial, cache and state roots, and slot selection,
   as in [Recovering from a forwarding failure](#recovering-from-a-forwarding-failure):

   ```sh
   ./run-one-shot.sh "$TAG" --continue --fastboot-serial "$SERIAL" \
     --slots both --execute-hardware
   ```

`--continue` verifies the written boot slots before staging anything, and does
not reflash. This route has been confirmed on one Echo 2nd Gen
([#293](https://github.com/aslater3/LibreEcho/issues/293)). If you have a native
Linux machine, use it instead.

### The product does not match the release

The installer refuses to write when the device's fastboot product does not match
the release target. Do not force it with `--target`. Confirm that you are using
the bundle for this device.

An Echo 2nd Gen that reports `BISCUIT` is on the old boot chain; see
[Kaeru migration](#echo-2nd-gen-on-the-old-boot-chain-kaeru-migration).

### `boot_a_x readback hash mismatch`

The unit runs the Kaeru boot chain on the old `_x` partition table. Kaeru has
no `_x` redirect, so `flash boot_a` wrote the old p17 wrapper instead of
p10. Current installers stop before writing on such a unit with
`runs the Kaeru chain ... on the legacy _x partition table`; the fix is the
same. With LibreEcho running and ADB connected, convert only the partition
table with the
[Kaeru migration kit](../../tools/radar-kaeru-migration/README.md), dry run
first:

```sh
./migrate.sh -s SERIAL --gpt-fix --dry-run
./migrate.sh -s SERIAL --gpt-fix --verify
```

The second command converts the table and leaves the unit in fastboot. Then
reinstall with `--reinstall`, the board's `--target` and a new `--install-id`
(the kit prints the exact command):

- **Echo 2nd Gen (`radar_puffin`):** `--verify` expects `product=RADAR`. If the
  unit is still on the old boot chain, the kit refuses `--gpt-fix`; run the
  full [Kaeru migration](#echo-2nd-gen-on-the-old-boot-chain-kaeru-migration)
  instead.
- **Echo Dot (`biscuit`):** `--verify` expects `product=BISCUIT`. The kit only
  accepts a Dot already on the Kaeru chain with the reviewed `_x` table, and
  never runs the full boot-chain migration on a Dot. See
  [Echo Dot already on the Kaeru chain](../../tools/radar-kaeru-migration/README.md#echo-dot-already-on-the-kaeru-chain-with-an-_x-table).

### The device is locked and no Amonet ZIP was provided

Pass the pinned archive with `--amonet-zip`. The installer requires it only when
`unlock_status` is not `true`.

### The Lidar unit is stock and no chain was provided

Pass `--build-lidar-chain` to build the chain here from the unit's own `lk_a`
and `tee1`. The installer requires it only for a stock
Lidar unit; a unit that already answers `fastboot oem kaeru-version` does not
need it. `--build-lidar-chain` also needs the Arm GNU Toolchain 15.2.Rel1
(both `arm-none-linux-gnueabihf-` and `arm-none-eabi-`), `git`, `make` and
`python3` with `venv` and `pip`; the installer names any missing program before
it clones or writes anything.

### The Amonet ZIP is refused

The archive's SHA-256 or size does not match the pin, the device reported an
empty `lk_build_desc`, or, on the Echo 2nd Gen, its LK build is not one of the
builds listed for `radar_puffin`. Use the exact archive named in the table
above. The Echo Dot accepts any non-empty LK build; the default payload covers
builds without a reviewed mapping.

### Browser installer: no pinned unlock payload

The browser installer has not confirmed compatibility with this build.
Stop here. Do not retry with another installer or substitute files.
Share only the model, release tag and redacted error text in
[issue #359](https://github.com/aslater3/LibreEcho/issues/359).
Remove serial numbers, MAC addresses and account details.

### The brick step reports `eMMC-RO` or `Device mismatch`

These are hard stops. The installer does not retry them. Preserve the log and the
exact error text, and do not try another payload.

### Installer reports `unlock_status` is `false`

Installation has not succeeded. This status alone does not tell you
whether the device was changed or whether it will boot.
Stop here. Do not retry or edit the saved installer state.
Share only the model, release tag and redacted error text in
[issue #367](https://github.com/aslater3/LibreEcho/issues/367).
Remove serial numbers, MAC addresses and account details.

### Installer reports a write failure

Stop and note the error message. Do not try a different partition or image. Ask
for help with the release version, board revision, and error message.

### Updates fail or **Internet** is not shown as reachable

The **Internet** status on the **Network** page only tells you whether your
gateway answered a ping. If your firewall blocks ping, the status can show
**Not verified** (**Unavailable** in older releases) while the connection
works.

Check your firewall or VLAN rules and allow this traffic from the Echo:

- ICMP echo (ping) to the gateway. If the gateway stops answering after it
  worked earlier in the same boot, LibreEcho reconnects Wi-Fi, resets the
  interface and may restart once. This can interrupt a download.
- DNS to the servers shown on the **Network** page. This is often the gateway
  itself, so a rule that blocks the gateway can also block DNS.
- Outbound HTTPS (TCP 443), to download updates.
- Outbound NTP (UDP 123), to keep the clock correct. HTTPS needs a correct
  clock.

Then open **System** and select **Check for updates**. If it still fails,
**Check result** shows the cause:

| Check result | Older releases show | What to check |
|---|---|---|
| DNS lookup failed | `download_dns` | DNS is blocked or the DNS server is wrong |
| Could not connect to the update server | `download_connect` | Outbound HTTPS is blocked |
| Connection timed out | `download_timeout` | Traffic is dropped, or the connection is very slow |
