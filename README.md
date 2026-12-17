<div align="center">

<img src="assets/libreecho-mark.svg" alt="LibreEcho logo" width="88">

# LibreEcho

### A local-first voice assistant and music player for your Echo.

[![Platform checks](https://github.com/aslater3/LibreEcho-Platform/actions/workflows/ota-release.yml/badge.svg?branch=main)](https://github.com/aslater3/LibreEcho-Platform/actions/workflows/ota-release.yml)
[![UI checks](https://github.com/aslater3/LibreEcho-UI/actions/workflows/checks.yml/badge.svg?branch=main)](https://github.com/aslater3/LibreEcho-UI/actions/workflows/checks.yml)
[![Latest stable release](https://img.shields.io/github/v/release/aslater3/LibreEcho?display_name=tag&label=stable&logo=github)](https://github.com/aslater3/LibreEcho/releases/latest)
[![Website](https://img.shields.io/badge/site-libreecho.org-16c7d9)](https://libreecho.org/)

[Visit libreecho.org](https://libreecho.org/) | [Join us on Discord](https://discord.gg/5zBcTWjU4H) | [Latest stable release](https://github.com/aslater3/LibreEcho/releases/latest) | [Support the project](https://buymeacoffee.com/libreecho)

</div>

LibreEcho replaces Amazon’s software on the **Echo (2nd Gen)** and **Echo Dot
(2nd Gen)**. Set timers, play music and use voice commands without Alexa or
Home Assistant. Wake word detection, speech recognition and spoken replies can
all run on the speaker. Manage it from a browser on your home network, or
connect it to Home Assistant as a voice satellite.

## Install or update

| Your speaker | Where to start |
|---|---|
| Still running Amazon software | Check the model below, then choose an installer. |
| Running LibreEcho 0.14.x | In the control centre, go to **System › System update › Check for updates**, then **Install update** and **Reboot**. No USB cable needed. |
| Running LibreEcho 0.13.x | [Reinstall over USB](docs/install/README.md#already-running-libreecho). The 0.13 updater cannot read the signed 0.14 update format. |
| Installation interrupted | [Troubleshoot the installation](docs/install/README.md#troubleshooting) before starting over. A reinstall erases your settings. |

[Latest stable release and notes](https://github.com/aslater3/LibreEcho/releases/latest) ·
[All releases, including development builds](https://github.com/aslater3/LibreEcho/releases)

## Supported devices

The stable release includes both models, even though its tag starts with
`radar-puffin`. The installer selects the build by the device’s fastboot product.

| Device | Target | Fastboot product | USB connection |
|---|---|---|---|
| **Echo (2nd Gen)** | `radar_puffin` | `RADAR` | Pogo-pin adapter or soldered cable on the base contacts |
| **Echo Dot (2nd Gen)** | `biscuit` | `BISCUIT` | Data-capable micro-USB cable; no opening required |

Both run Linux 6.1 on the MediaTek MT8163, with speaker tuning for each model.
If a full-size Echo reports `BISCUIT`, **stop** and read the
[old boot chain guidance](docs/install/README.md#echo-2nd-gen-on-the-old-boot-chain-kaeru-migration).

## First installation

> [!WARNING]
> Installation replaces the stock software and **erases user data**, including
> accounts, Wi-Fi settings and pairings. Unplug the Echo before connecting,
> moving or removing the adapter on its base. No shorting is needed.

- **Browser (preview):** The [WebUSB installer](https://libreecho.org/#web-installer)
  runs in desktop Chrome or Edge. It has not been fully tested.
- **Linux:** Read the [Echo 2nd Gen one-shot installation guide](docs/install/README.md)
  before following the quick start below. It covers both models, required files,
  safety checks and recovery. A [rootless Podman option](docs/install/podman.md)
  is also available.

## Linux quick start

### 1. Get the host tools

You need a Linux computer with `bash`, `curl`, Python 3, `adb`, `fastboot` and
`e2fsprogs`. On Debian/Ubuntu:

```sh
sudo apt-get update
sudo apt-get install adb fastboot e2fsprogs
```

### 2. Connect the device in fastboot

- **Echo 2nd Gen:** remove only the outer cover on the base and seat a pogo-pin
  adapter on the six gold USB contacts. A printable keyed plug is in
  [`tools/`](tools/README.md#echo-gen-2-pogo-pin-plug-v6-keyed). Alternatively,
  solder a USB cable to the D+, D− and GND pads using the
  [disassembly guide](docs/disassembly/echo-gen-2/README.md).
  With the power adapter unplugged, connect USB to the computer, then hold
  **Action** and plug the power in.
- **Echo Dot 2nd Gen:** hold **Action** and plug a data-capable micro-USB cable
  from the computer into the Dot. The cable also powers it.

A device that has already run LibreEcho (unlocked with Kaeru) ignores
**Action**. Hold **Volume Down (−)** on its own instead. See
[Which button to hold](docs/install/README.md#which-button-to-hold).

Check that the computer sees it:

```sh
fastboot devices
fastboot getvar product   # RADAR = Echo 2nd Gen, BISCUIT = Echo Dot 2nd Gen
```

### 3. Run the installer

```sh
TAG=latest
curl -fL -o run-one-shot.sh "https://raw.githubusercontent.com/aslater3/LibreEcho/main/tools/run-one-shot.sh"
chmod +x run-one-shot.sh
./run-one-shot.sh "$TAG" --fastboot-serial auto --slots both --execute-hardware
```

`latest` resolves to the current stable release. The wrapper checks the
installer against the release checksums before running it, and the installer
verifies everything it downloads.

**Locked (stock) devices** also need the Amonet unlock archive for their model,
by Roger Ortiz ([@R0rt1z2](https://github.com/R0rt1z2)) and k4y0z (see
[Credits](#credits)). LibreEcho does not redistribute it: supply the exact file and pass
it with `--amonet-zip`. The installer checks its size and SHA-256 and refuses
any other file.

| Device | Archive | SHA-256 |
|---|---|---|
| Echo 2nd Gen | `amonet-radar-v1.0.0.zip` | `ecdb07bc05a508532e5ffed77121592d492b1a91572839e0f17545421f398f1a` |
| Echo Dot 2nd Gen | `amonet-biscuit-v2.0.0.zip` | `98297293701082bc7272efe077f941c56fc7b6e1f27ef6f2e93b6e4c6fc7b62d` |

```sh
./run-one-shot.sh "$TAG" --amonet-zip ~/Downloads/amonet-biscuit-v2.0.0.zip \
  --fastboot-serial auto --slots both --execute-hardware
```

### 4. Finish setup

Leave the installer running and USB connected until setup finishes. If the
browser does not open, visit `http://127.0.0.1:18080/setup.html` on the
computer running the installer. Create an administrator account and join Wi-Fi.
If the setup page disappears after a reboot, see
[Recovering from a forwarding failure](docs/install/README.md#recovering-from-a-forwarding-failure).

After setup, open `http://libreecho.local:8080/` or `http://<device-ip>:8080/`
from your home network.

## Recovery and reinstallation

To resume an interrupted installation, use `--continue` with the same release.
To start over, follow the [reinstallation guide](docs/install/README.md#reinstalling-over-an-existing-installation).
**Reinstalling erases user data.** For routine updates, use the control centre instead.

### Early Echo 2nd Gen installations

The [Radar migration guide](tools/radar-kaeru-migration/README.md) covers
full-size Echo devices that still identify as `BISCUIT`. This is not the
normal Echo Dot installation path.

### Going back to stock Fire OS

To put Amazon's Fire OS and Alexa back on a LibreEcho unit, follow
[Going back to stock Fire OS](docs/install/restore-stock.md). It flashes
Amazon's own update package from TWRP into both slots. The bootloader stays
unlocked.

## What you get

- **A voice assistant on the device.** Wake word, speech-to-text and
  text-to-speech run locally, with Local and Custom voice modes and an optional
  local LLM endpoint. Timers, weather (including Met Office models and UK
  postcode lookup) and an optional spoken clock.
- **Home Assistant.** A native ESPHome API satellite: adopt the device through
  the ESPHome integration for voice, media, announcements and timers. Timers,
  alarms, radio, AirPlay, Bluetooth and the local voice modes keep working when
  Home Assistant is down: see
  [What keeps working when Home Assistant is down](docs/without-home-assistant.md).
- **Music and audio.** Stream over Bluetooth or AirPlay, sync rooms with
  [Music Assistant and Sendspin](docs/audio/sendspin.md), tune in to internet
  radio or browse music on USB storage. Adjust how far music dips while the
  assistant listens and replies under **Audio**.
- **Lights and clocks.** Enable the directional listening ring or Aurora idle
  lighting, or pair an Echo Wall Clock over Bluetooth to display timers, alarms
  and reminders. These options are off by default.

- **Nursery.** A baby monitor that streams to phones, including iPhone Safari,
  plus white, pink and brown noise and sleep sounds with an optional heartbeat.
  The Action button can switch a sleep sound on and off.
- **A web control centre.** Device, audio, wake word, network, buttons, logs,
  diagnostic export and factory reset, all on your own network.
- **Safe updates.** Each update installs a complete, signed generation. The
  previous one stays until the new one has booted and confirmed, so a failed
  update falls back cleanly. Updates come from `dl.libreecho.org` with GitHub as
  a fallback, and can install automatically if you opt in.
- **Optional SSH**, off until you turn it on in the web interface, and signed in
  with the control centre's accounts.

## Privacy

Local voice mode runs on the speaker. Features such as weather, internet radio
and remote voice services use the network.

By default, LibreEcho sends an anonymous weekly active-device count. It includes
hardware, version and update channel, but no serial number, MAC address or
account. From 0.14.5, turn it off under **Privacy › Active-device count**.
In 0.14, the separate health, usage and crash report options record your choice
but send no reports. See [Privacy and telemetry](docs/privacy.md) for the exact
fields and defaults.

## Other devices

The **Echo Plus (2nd Gen)** (`lidar`) is an [experimental port](https://github.com/aslater3/LibreEcho/pull/451)
on the 0.15 development line, not a supported target of the 0.14 stable installer.
Do not use the instructions above for other Echo models.

See the [hardware compatibility table](https://libreecho.org/#hardware) or
use the [porting guide](docs/porting/README.md) to work on another model.

## Repositories

| Repository | Owns |
| --- | --- |
| [`LibreEcho`](https://github.com/aslater3/LibreEcho) | Hosted image CI, documentation, support, roadmap, issues, release notes, and OTA distribution |
| [`LibreEcho-Platform`](https://github.com/aslater3/LibreEcho-Platform) | ARM32 product tooling, initramfs, feature packaging, and OTA verification/build inputs; the historical 3.18 tree remains here for compatibility |
| [`LibreEcho-Linux`](https://github.com/aslater3/LibreEcho-Linux) | MT8163 Linux 6.1 kernel on upstream stable history, with kernel-side platform changes and the in-tree connectivity stack. Replaces the archived [`LibreEcho-Linux-6.1`](https://github.com/aslater3/LibreEcho-Linux-6.1), which holds the source for releases up to 0.14.4 |
| [`LibreEcho-UI`](https://github.com/aslater3/LibreEcho-UI) | Web control centre, HTTP API, service daemons, and UI tests |
| [LibreEcho-Installer-Web](https://github.com/aslater3/LibreEcho-Installer-Web) | Browser installer site |

See [Contributing](CONTRIBUTING.md) for where to send changes and the
[build guide](build/README.md) for image and release workflows.

## Hardware modifications

Optional, irreversible changes to the device itself.

| Guide | What it enables |
|---|---|
| [Adding a USB tail](docs/usb-tail-mod.md) | ADB and external USB storage on the Echo 2nd Gen, by bringing a short cable out of the case |

## Credits

LibreEcho could not be installed on a stock Echo without the bootloader unlock
work of others. We are grateful to:

- **Roger Ortiz ([@R0rt1z2](https://github.com/R0rt1z2))**: the
  [Amonet](https://github.com/R0rt1z2/amonet) BootROM/Preloader exploit chains
  for Amazon Echo devices, [kaeru](https://github.com/R0rt1z2/kaeru) (the
  LK-stage patch that current unlock chains install), and related tooling. The
  `--amonet-zip` archives the installer accepts are his work.
- **[k4y0z](https://github.com/k4y0z)**: Amazon/MediaTek exploit, bootloader
  and device research behind the Amonet chains.
- **Ilya Zhuravlev ([@xyzz](https://github.com/xyzz))**: the original
  [Amonet](https://github.com/xyzz/amonet) MediaTek BootROM exploit.
- **B. Kerler ([@bkerler](https://github.com/bkerler))**:
  [mtkclient](https://github.com/bkerler/mtkclient), MediaTek communication and
  flashing infrastructure.

LibreEcho does not redistribute their work; it is used under its own licences.
Full third-party notices are in
[release/THIRD_PARTY_NOTICES.md](release/THIRD_PARTY_NOTICES.md).

## Support

Use the [issue tracker](https://github.com/aslater3/LibreEcho/issues/new/choose)
for reproducible bugs and hardware problems. Include the device model (Echo or
Echo Dot), LibreEcho version, active slot, relevant logs or a diagnostic
bundle, and the smallest reliable reproduction. Do not include Wi-Fi passwords,
API tokens, or private keys. For setup help, join us on
[Discord](https://discord.gg/5zBcTWjU4H).

Security vulnerabilities must not be filed publicly. Read
[SECURITY.md](SECURITY.md) for supported versions, the private reporting
route, response targets, redaction requirements and release-withdrawal
guidance. Published advisories are archived in
[SECURITY-ADVISORIES.md](SECURITY-ADVISORIES.md).

## License

This repository uses the [MIT License](LICENSE). Component repositories may carry
their own copies of the license and additional notices. Release bundles also
contain third-party components under their own licences, including a
noncommercial wake-word model; read each release's notes before redistributing.