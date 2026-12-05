# Installing LibreEcho on the Echo Plus 2nd Gen (Lidar)

> Target `lidar`, MediaTek MT8167, ARM64 kernel with the shared ARM32
> userspace. Lidar is **experimental**: the target descriptor keeps
> `hardware_accepted: false` until the acceptance test passes on hardware, and
> the web installer hides it. The CLI installer refuses an unaccepted target
> too, unless it is given the explicit `--accept-unaccepted-target` opt-in.
> It prepares a stock unit from the
> MT8167 boot ROM with a chain built on the host from the unit's own donors
> (`--build-lidar-chain`),
> backs up the boot chain and proves a restore before the chain write,
> then installs like the other models when invoked with an explicit
> `--target lidar`. The step-by-step procedure and the troubleshooting are in
> the [installation guide](README.md). This page covers only where Lidar
> differs from `radar_puffin` and `biscuit`.

## How Lidar differs

| | radar_puffin / biscuit | lidar |
|---|---|---|
| Unlock route | Amonet ZIP with a fastbrick payload, run by the installer | Chain built on the host from the unit's own `lk_a` and `tee1` (`--build-lidar-chain`) with the Kaeru, Koboreru and 2019 preloader images, plus the amonet BROM flow |
| Entry mode | USB fastboot on the stock device | MT8167 BROM on a stock unit (see below); fastboot only after the chain install |
| Fastboot product | `RADAR` / `BISCUIT` | `LIDAR` |
| Boot slots | `boot_a` / `boot_b`, readback accepts `*_x` names | `boot_a` / `boot_b` only; the Kaeru GPT has no `_x` stores |
| userdata | target-specific accepted sizes | the size the live GPT reports, from the installer's safe bounds (2137088 to 33554432 sectors; 9647071 on the reviewed unit, 9974751 on the 4 MiB boot-area unit); formatted by the installer |
| expdb, stock BROM | not read | the backup and the restore drill stop before writing when expdb already starts with the Kaeru magic `88 16 88 58`; that means the unit already runs Kaeru |
| expdb, fastboot | not read | before each flash write, bytes 0 to 15 must start with the MTK image magic `88 16 88 58`; a `FASTBOOT_PLEASE` marker there means the chain is broken |
| Kernel | `mt8163_arm32_defconfig`, Radar DTB | `mt8167_arm64_defconfig`, `libreecho-lidar.dtb`; OTA payloads stay ARM32 (armv7 userspace) |
| Release | product-wide `radar-puffin-*` tags | same product-wide tag; Lidar assets are named `libreecho-lidar-*` |

## Entering BROM, not fastboot

A stock Lidar unit never reaches fastboot on its own: the stock MT8167
bootloader does not provide it. A fresh install starts in the boot ROM (BROM)
instead, and the installer drives every stage from there.

1. Unplug the Echo's power adapter.
2. Connect USB to the pads on the base board.
3. Press and hold the **Action** button and plug the power adapter in while
   still holding it.

The host then sees the MediaTek BROM USB device, `0e8d:0003` (a normal boot
enumerates `0e8d:2000` instead); check with `lsusb`. If a stage reports that
the unit is absent, unplug the power, re-enter BROM, and run the installer
again. Once the chain is installed, hold the **Action** button at power-on to
reach Kaeru fastboot, where `fastboot getvar product` answers `LIDAR`. Unlike
the MT8163 models, the Lidar Kaeru chain uses Action, not Volume Down, for
fastboot.

## The chain build

No Lidar archive is published or hosted. The installer builds the chain on
your own machine from this unit's own parts, at pinned source commits:

- Kaeru from the unit's own `lk_a`, at the pinned Kaeru commit;
- Koboreru `tee-payload.bin` from the unit's own `tee1`, at the pinned
  Koboreru commit;
- the amonet `modules/` and `brom-payload/` tree, at the pinned amonet commit.

The source commits are constants in the installer (`LIDAR_CHAIN_SOURCES`);
every fetch is checked out at the exact commit, so a moved branch cannot change
what is built. The unit's donors come from the backup the installer takes
before any write, and the reviewed-digest check (the same one the lab path
uses) runs before either image is built.

The build needs, on `PATH`:

- the Arm GNU Toolchain 15.2.Rel1 for x86_64, with both the
  `arm-none-linux-gnueabihf-` and `arm-none-eabi-` programs (the Ubuntu
  `gcc-arm-none-eabi` and `gcc-arm-linux-gnueabihf` packages are not the
  pinned toolchain, but their program names work);
- `git`, `make` and `python3` with the `venv` module and `pip`;
- network access to the three fork repositories, PyPI and the pinned `liblk`
  commit.

The installer refuses before cloning anything when a tool is missing and names
the missing programs. It creates a private virtualenv for Kaeru's and
Koboreru's helpers and writes it only under the state directory.

```sh
./run-one-shot.sh "$TAG" --target lidar \
  --build-lidar-chain \
  --accept-unaccepted-target \
  --fastboot-serial auto --slots both --execute-hardware
```

The signed 2019 preloader for boot area 1 comes from the unit's own BOOT0. A unit
is supported only when its BOOT0 holds the pinned 2019 preloader and its `lk_a`
and `tee1` match a reviewed donor; no such unit has been confirmed yet.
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

The stock `lk_a` and `tee1` must also be a reviewed build: their SHA-256
digests are in [`release/lidar-donors.json`](../../release/lidar-donors.json)
with the firmware each came from. The installer refuses an unknown donor before
the chain build and before the chain write. If your unit's stock boot chain is
a different
firmware version, open an issue with the firmware version and the two digests
(never the images, a path or a serial) so it can be reviewed and added.

The installer requires each chain file to be a non-empty regular file and
checks `preloader.img` against SHA-256
`fb987ad9cd2af5e4d86e6476f1f154e555795d915d247a23110b80ed0363de45` before
any write. It then runs `modules/lidar_chain.py --preloader ... --kaeru ...
--tee ... --yes`; the writer owns the boot-chain writes and
its log under the install ID.

## Backup and restore drill

Before the chain writer changes anything on a stock unit, the installer runs
the same gates the lab flow uses, in this order:

1. **Identify:** the BROM reports hwcode `0x8167`, the reviewed eMMC sizes and
   a 512-byte sector size; anything else is refused.
2. **Back up:** BOOT0 (`boot0`), BOOT1 (`boot1`), both GPTs (`gpt`,
   `gpt_backup`), `lk_a`, `tee1` and `expdb` are each read twice. The second
   read must hash to the first, and the first read is written to the backup
   directory. A `backup-manifest.json` records each file's size and SHA-256;
   the installer re-verifies the whole set from that manifest before it
   continues. An existing manifest is never overwritten.
3. **Restore drill:** after re-verifying the backup, the installer checks that
   `boot1` still matches, then rewrites the GPT, `expdb`, `tee1` and BOOT0 with
   their own backed-up bytes and reads each one back. BOOT0's sector 0 is
   written last. Any mismatch stops the install before the chain write.
   `boot1` is read and compared but never written.
4. **Stock-boot check:** remove USB and power, confirm the unit still starts
   normally, then power off, hold the Action button and apply power to return
   to BROM. Type `stock-boot-ok` when asked.

The backup lives on your host, never in the checkout:
`<state-root>/lidar-backup/<install-id>` by default (usually
`~/.local/state/libreecho-installer/lidar-backup/default`). Pass
`--lidar-backup-dir DIR` to put it elsewhere; a path inside a git checkout is
refused. Keep the directory: it holds this unit's own stock boot chain, and
its `lk_a.bin` and `tee1.bin` are the stock donors the chain build patches.
The drill report is `drill-report.json` in the same directory.

The installer also refuses a target whose `release/targets/<target>.json`
keeps `hardware_accepted: false` (Lidar today) unless you pass
`--accept-unaccepted-target`. That flag is for the owner's acceptance runs;
without it the CLI and web installers both decline the experimental target.

## Restoring the stock boot chain

If a chain write fails partway, a rerun stops at the restore drill pre-check.
Restore the verified backup instead. The restore action writes this unit's own
stock backup back over the GPT, `expdb`, `tee1` and BOOT0 area 1 (sector 0
last). It reads each area back after writing and never writes boot area 2.
Put the unit in BROM, then run:

```sh
python3 tools/libreecho-install.py lidar-restore --install-id <id> --lidar-backup-dir <backup dir>
```

The action checks the backup manifest and the reviewed donors first. Nothing is
written until you type `restore-stock-boot-chain` at the prompt.

## What the chain install writes

`lidar_chain.py` runs non-interactively and performs the writes in this order:

1. BROM handshake, payload load and MT8167 chip identify.
2. GPT sanity (`expdb` and `tee1` present) and BOOT0 sanity (`EMMC_BOOT`,
   `BRLYT`).
3. The preloader header in BOOT0 area 1 is cleared first.
4. `expdb` receives the Kaeru image, then `tee1` receives the Koboreru TEE.
5. BOOT0 area 1 receives the signed 2019 preloader, sector 0 last.
6. Each written area is verified by readback, then the unit reboots.

BOOT1 (area 2) is never written. It holds device-unique data, and the writer
does not touch it, RPMB or `misc`. The installer requires the writer's final
`AMONET LIDAR CHAIN WRITTEN` line before it does anything else; any other
ending means the chain is incomplete.

## After the chain

When `fastboot getvar product` answers `LIDAR`, the installer formats
`userdata` at the size the live GPT reports (9647071 sectors on the reviewed
unit, 9974751 on the 4 MiB boot-area unit; other Echo Plus 2nd Gen eMMCs
differ in the last partition) and writes both boot slots with verified
readbacks. The Lidar userdata image programs at
most 256 MiB of allocated ext4 blocks; Radar and Biscuit keep their 64 MiB
limit. The installer never erases `expdb`; the Kaeru header there is the
unlock proof.

A unit that already runs the Kaeru chain starts in fastboot (**Action** at
power-on) and skips the BROM and chain stages entirely.

## Validation and recovery

- `/etc/libreecho/target` reads `target_id=lidar`, `hw_profile=lidar@1`.
- `/data/libreecho/update/boot-health` reports `state=confirmed` on the
  expected slot; A/B fallback rolls back automatically after three failed
  boots on a slot.
- Return to stock only with a verified boot-chain backup. Never restore
  `expdb` alone; see the
  [boot-chain safety rules](../../AGENTS.md#boot-chain-safety).
- To return to fastboot, hold the Action button at power-on. The Kaeru chain
  boots to fastboot like the other targets.
