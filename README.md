<div align="center">

<img src="assets/libreecho-mark.svg" alt="LibreEcho logo" width="88">

# LibreEcho

### Give your Echo a second life.

An open-source, local-first voice assistant and music player for Echo speakers.

[![Platform checks](https://github.com/aslater3/LibreEcho-Platform/actions/workflows/ota-release.yml/badge.svg?branch=main)](https://github.com/aslater3/LibreEcho-Platform/actions/workflows/ota-release.yml)
[![UI checks](https://github.com/aslater3/LibreEcho-UI/actions/workflows/checks.yml/badge.svg?branch=main)](https://github.com/aslater3/LibreEcho-UI/actions/workflows/checks.yml)
[![Latest stable release](https://img.shields.io/github/v/release/aslater3/LibreEcho?display_name=tag&label=stable&logo=github)](https://github.com/aslater3/LibreEcho/releases/latest)
[![Website](https://img.shields.io/badge/site-libreecho.org-16c7d9)](https://libreecho.org/)

[Visit libreecho.org](https://libreecho.org/) | [Join us on Discord](https://discord.gg/5zBcTWjU4H) | [Latest stable release](https://github.com/aslater3/LibreEcho/releases/latest) | [Support the project](https://buymeacoffee.com/libreecho)

</div>

LibreEcho replaces Amazon’s software on the **Echo (2nd Gen)** and **Echo Dot
(2nd Gen)**. Play music, set timers and use voice commands without Alexa.
Wake word detection, speech recognition and spoken replies can all run on
the speaker. Manage it from a browser on your home network, or connect it
to Home Assistant as a voice satellite.

## What you get

- **A voice assistant on the device.** Wake word, speech-to-text and
  text-to-speech run locally, with Local and Custom voice modes and an optional
  local LLM endpoint. Timers, weather (including Met Office models and UK
  postcode lookup) and an optional spoken clock.
- **Home Assistant.** Connect through the ESPHome integration for voice,
  media, announcements and timers. Timers,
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
- **Nursery.** An audio-only baby monitor that streams to phones, including iPhone Safari,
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

## Why LibreEcho?

We’re a grassroots project built by people who want to keep using the
speakers they already own. We focus on a small range of screenless Echo
speakers so we can test each model thoroughly. Our goal is to make LibreEcho
easy to install, simple to use every day and reliable across updates.

You can play music over Bluetooth and use local voice commands without
a LibreEcho account, a subscription or Home Assistant.

## Supported devices

| Speaker | What you need to connect it |
|---|---|
| **Echo Dot (2nd Gen)** | A micro-USB data cable. You can leave the case closed. |
| **Echo (2nd Gen)** | A pogo-pin adapter or a soldered USB cable for the contacts under the base cover. See the [printable adapter](tools/README.md#echo-gen-2-pogo-pin-plug-v6-keyed). |

The stable release covers both models, even though its name starts with
`radar-puffin`. The installer selects the matching build.
[Check your model](https://libreecho.org/#hardware) before you start.

## Install or update

| Your speaker | Where to start |
|---|---|
| Still running Amazon software | [Choose an installer](#first-installation). |
| Running LibreEcho 0.14.x | In the control centre, go to **System › System update › Check for updates**, then **Install update** and **Reboot**. No USB cable needed. |
| Running LibreEcho 0.13.x | [Reinstall over USB](docs/install/README.md#already-running-libreecho). The update format changed in 0.14. Reinstalling erases your settings. |
| Installation interrupted | [Troubleshoot the installation](docs/install/README.md#troubleshooting) before starting over. A reinstall erases your settings. |

[Latest stable release and notes](https://github.com/aslater3/LibreEcho/releases/latest) ·
[All releases, including development builds](https://github.com/aslater3/LibreEcho/releases)

## First installation

> [!WARNING]
> Installation replaces the stock software and **erases user data**, including
> accounts, Wi-Fi settings and pairings. Unplug the Echo before connecting,
> moving or removing the adapter on its base. No shorting is needed.

| Installation method | Where to start |
|---|---|
| [Linux installation guide](docs/install/README.md) | Follow the step-by-step guide for either speaker. It lists the tools and files you need, including the separate archive required for a stock device. |
| [Browser installer (preview)](https://libreecho.org/#web-installer) | Use Chrome or Edge on a desktop computer. This route is still being tested. |
| [Linux with rootless Podman](docs/install/podman.md) | Run the Linux tools in a container. |

If a full-size Echo identifies itself as `BISCUIT`, **stop** and read the
[guidance for early Echo installations](docs/install/README.md#echo-2nd-gen-on-the-old-boot-chain-kaeru-migration).

### Finish setup

After a Linux installation, leave the installer running and USB connected
until setup finishes. If the browser does not open, visit
`http://127.0.0.1:18080/setup.html` on the computer running the installer.
Create a local administrator account and join Wi-Fi.

Once connected, open [the control centre](http://libreecho.local:8080/)
on your home network. If the name doesn’t resolve, use
`http://<device-ip>:8080/`.

## Privacy

Local voice mode runs on the speaker. Features such as weather, internet radio
and remote voice services use the network.

By default, LibreEcho sends an anonymous weekly active-device count. It includes
hardware, version and update channel, but no serial number, MAC address or
account. From 0.14.5, turn it off under **Privacy › Active-device count**.
In 0.14, the separate health, usage and crash report options record your choice
but send no reports. See [Privacy and telemetry](docs/privacy.md) for the exact
fields and defaults.

## Recovery and troubleshooting

- [Resume an interrupted installation](docs/install/README.md#troubleshooting) using the same release.
- [Recover a missing setup page](docs/install/README.md#recovering-from-a-forwarding-failure) after a reboot.
- [Reinstall LibreEcho](docs/install/README.md#reinstalling-over-an-existing-installation) to start again. **This erases user data.**
- [Restore Amazon’s Fire OS and Alexa](docs/install/restore-stock.md). The bootloader stays unlocked.

## Community and support

Join us on [Discord](https://discord.gg/5zBcTWjU4H) for setup help or to
share feedback. Testing a release, improving a guide and
[contributing code](CONTRIBUTING.md) all help keep LibreEcho running.
[Voluntary donations](https://buymeacoffee.com/libreecho) help cover
development costs, primarily AI subscriptions.

Use the [issue tracker](https://github.com/aslater3/LibreEcho/issues/new/choose)
for reproducible bugs and hardware problems. Include the device model (Echo or
Echo Dot), LibreEcho version, active slot, relevant logs or a diagnostic
bundle, and the smallest reliable reproduction. Do not include Wi-Fi passwords,
API tokens, or private keys.

Security vulnerabilities must not be filed publicly. Read
[SECURITY.md](SECURITY.md) for supported versions, the private reporting
route, response targets, redaction requirements and release-withdrawal
guidance. Published advisories are archived in
[SECURITY-ADVISORIES.md](SECURITY-ADVISORIES.md).

## Speakers in development

- **Echo Plus (2nd Gen)** (`lidar`) — LibreEcho 0.15 will include
  [experimental support](https://github.com/aslater3/LibreEcho/pull/451).
  The 0.14 stable installer covers only the Echo and Echo Dot listed above.
- **Echo Studio (1st Gen)** (`octave`) — Work is under way and **we need help**.
  If you own a Studio and can help with testing when a build is ready, or
  have experience with embedded Linux or speaker audio, [join us on Discord](https://discord.gg/5zBcTWjU4H)
  and mention Echo Studio.

Please don’t use the installation steps above for either speaker.

Community ports are welcome. The [porting guide](docs/porting/README.md)
explains how to contribute. Official support depends on repeatable testing
and ongoing maintenance for each speaker.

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

## License

This repository uses the [MIT License](LICENSE). Component repositories may carry
their own copies of the license and additional notices. Release bundles also
contain third-party components under their own licences, including a
noncommercial wake-word model; read each release's notes before redistributing.