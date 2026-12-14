# LibreEcho third-party notices and distribution boundaries

LibreEcho is a mixed-license collective work. Source code, model weights,
firmware data, and third-party runtimes remain under their respective licenses.
Nothing in this file relicenses a third-party work.

The machine-readable component catalog is `release/components.json`. Exact
source commits, payload hashes, and artifact hashes are recorded in the release
provenance and SPDX 2.3 SBOM. Each separate feature payload also embeds its own
complete notices and component inventory.

## Core boot image and OTA

- **libogg 1.3.5, opus 1.4, and opusfile 0.12** — BSD-3-Clause; the radio
  daemon links a static ARM32 Opus decoder rebuilt from source-locked archives.
  The Platform source includes each complete upstream COPYING notice in
  `tools/mt8163-arm32/ui/opus/licenses/`; exact source pins and build instructions
  are recorded in `release/CORE-RUNTIME-SOURCE-OFFER.md`. libopusfile is built
  without HTTP/URL or TLS entry points.

- **Linux 6.18 and MT8163 product drivers** — GPL-2.0-only. Exact corresponding
  source is released from
  <https://github.com/aslater3/LibreEcho-Linux>.
- **LibreEcho Platform/initramfs tooling** — GPL-2.0-only. Exact corresponding
  source is released from <https://github.com/aslater3/LibreEcho-Platform>.
- **LibreEcho UI/services** — MIT. Exact source is released from
  <https://github.com/aslater3/LibreEcho-UI>.
- **AOSP `adbd`** — Apache-2.0, source-built at commit
  `4f247d753a8865cd16292ff0b720b72c28049786`; NOTICE is embedded.
- **BusyBox 1.37.0** — GPL-2.0-only. The release rebuilds it from the pinned
  upstream archive and checked-in public configuration; the source archive,
  configuration, build metadata, and exact shipped-binary hash accompany the
  candidate.
- **musl 1.2.5** — MIT, rebuilt from the pinned upstream archive.
- **`wpa_supplicant` 2.10** — BSD-3-Clause; the binary's complete `-L` notice is
  embedded. It is rebuilt with nl80211 preferred and WEXT retained as fallback.
- **libnl 3.11.0** — LGPL-2.1-only; the pinned source archive and public
  Platform build instructions allow rebuilding and relinking the statically
  incorporated `libnl-3` and `libnl-genl-3` code.
- **Mbed TLS 3.6.7** — Apache-2.0; rebuilt from the pinned upstream release
  archive as static ARM32 `libmbedcrypto`, `libmbedx509`, and `libmbedtls`
  archives and linked into the Web UI (`libreecho-web`) and the radio client
  (`libreecho-radiod`). The upstream `LICENSE` ships beside the archives and the
  pinned source + build record is named in
  `release/CORE-RUNTIME-SOURCE-OFFER.md`.
- **wireless-tools, wireless-regdb, libsodium, and TinyALSA** are source-locked and
  independently checked or rebuilt for the exact core-image/OTA outputs. Their
  GPL/LGPL, ISC, and BSD-3-Clause terms remain applicable.
- **glibc and GCC runtime code** retain their LGPL and GCC Runtime Library
  Exception terms. Their exact corresponding source archives, static-link
  relinkable objects, and build records are pinned by
  `release/CORE-RUNTIME-SOURCE-OFFER.md` and independently verified for each
  candidate.

### MT8163 audio FPGA bridge — included, documented-good-faith exception

`i2s_to_spi_v34.bin` is required by the known working microphone/audio FPGA
path and is included in the audio-capable candidate through the kernel's
`CONFIG_EXTRA_FIRMWARE` path. Its provenance and deliberate release decision
are documented in `release/FPGA-PROVENANCE.md` and Platform `firmware/WHENCE`.

No firmware-specific licence was found. The candidate therefore retains
`license=NOASSERTION`; the release gate accepts this component only because the
exact origin, community precedent, known-good size/hash, and explicit
non-licence finding are recorded. This is not a claim that postmarketOS or the
Linux package metadata grants a firmware-specific licence.

Known-good identity:

`77a558bacdaaf9e343f02f2d74f27a5f2bb2dc8b6d66cc2499b60ed14ef62fe6`

Any future replacement must match the recorded 30,964-byte size and SHA-256 or
be treated as a new release decision.

## Separate feature payloads

The following SquashFS files are independent release assets. Each must be
cleared for the selected release scope, preserve its own license conditions,
and pass the exact source-offer gate before release. The wakeword asset is
allowed only in the explicitly labelled `community-noncommercial` scope.

### AirPlay 2

The AirPlay payload contains Shairport Sync 5.6.2, NQPTP 1.2.9, a minimal FFmpeg
6.1.6 build, TinyALSA, Avahi, D-Bus, OpenSSL and their dynamic dependency
closure. The payload embeds:

- source license files for Shairport Sync, NQPTP, FFmpeg, and TinyALSA;
- the exact Debian copyright record for every copied runtime package;
- ALSA data-package copyright records; and
- a component/source-archive SHA-256 inventory.

Copyleft source is supplied from the pinned upstream archives and exact Debian
source packages recorded by the payload inventory.

The same payload carries the Sendspin player (`libreecho-sendspind`), a static
ARM executable built from the LibreEcho UI sources and the pinned Sendspin C++
SDK (Apache-2.0) with ArduinoJson (MIT), IXWebSocket (BSD-3-Clause), micro-flac
and micro-ogg-demuxer (Apache-2.0) and noise-c (MIT), statically linked against
glibc and the GCC runtime. `usr/local/share/licenses/libreecho-sendspin/` holds
each component's license text, the glibc and GCC runtime notices, and a
component/commit inventory; the pinned commits are listed in
`build/inputs/public-inputs.json`.

### Speech to text

The STT payload contains sherpa-onnx, ONNX Runtime, SpeexDSP, and the pinned
Apache-2.0 streaming Zipformer model. Its model notice, runtime notices, source
commits, and payload hash accompany the asset.

### Text to speech

The TTS payload contains sherpa-onnx, ONNX Runtime, eSpeak NG data, and two
Piper voices:

- `en_GB-northern_english_male-medium` — CC-BY-SA-4.0, OpenSLR SLR83;
- `en_GB-southern_english_female-low` — CC-BY-SA-4.0, OpenSLR SLR83.

Both ONNX graphs are unchanged from the pinned Piper revision
`ea046e8458f6acd997706d6e6066a022b42f6fb1`; LibreEcho adds only descriptive
metadata. Upstream and resulting hashes, model cards, attribution, and the full
CC-BY-SA-4.0 legal text are embedded. The prior `alan` model is not distributed
because its cited per-voice source record says “All Rights Reserved.”

### Wake word

The wakeword models come from openWakeWord v0.5.1 and are licensed
CC-BY-NC-SA-4.0. They are distributed as a distinct asset only for uses allowed
by that license. Recipients must preserve attribution, use the models
noncommercially, indicate modifications, and ShareAlike any adaptations. The
full legal text and exact model hashes are embedded.

The wake daemon runs the models on ExecuTorch with the XNNPACK delegate
(ExecuTorch and XNNPACK BSD-3-Clause; pthreadpool and cpuinfo BSD-2-Clause;
FP16 and FXdiv MIT; FlatCC runtime Apache-2.0), statically linked and built from
digest-pinned source archives. The melspectrogram and embedding models are also
embedded in the daemon converted, without other change, to ExecuTorch programs
by `tools/wakeword/export_executorch.py`; the original ONNX files ship beside it.

The dual-engine payload additionally includes the experimental microWakeWord
runtime (TensorFlow Lite Micro and FlatBuffers, Apache-2.0; KissFFT,
BSD-3-Clause; eyalroz printf, MIT) and the ESPHome micro-wake-word-models
collection (Apache-2.0). The exact source commits, archive and model digests are
recorded in `build/inputs/public-inputs.json`. These additions do not remove the
openWakeWord models or their noncommercial restrictions, or change release scope.

“Alexa” is a trademark of Amazon.com, Inc. The compatibility identifier does
not imply Amazon sponsorship or endorsement.

### Assistant

The assistant payload contains LibreEcho's provider-neutral local assistant
runtime plus curl and Mozilla CA-certificate material. It embeds curl and CA
certificate notices. Provider credentials are never included in release assets.

## Owner-device connectivity firmware — not redistributed

LibreEcho does not publish MT8163 vendor connectivity firmware. At runtime the
device imports required files locally and read-only from the owner's
`system_a`. The importer enforces path, size, and SHA-256 contracts and does not
upload or copy those bytes into public artifacts.

## Amonet/BROM installer integration — external dependency

Installer support remains available, but LibreEcho does not redistribute
Amonet archives, signed Amazon boot-chain partitions, or user-specific wrapper
images. Radar and Biscuit take an owner-supplied upstream Amonet ZIP. The Echo
Plus 2nd Gen (Lidar) has no ZIP: the owner builds Kaeru and Koboreru locally
from the unit's own `lk_a` and `tee1` and supplies the signed 2019 preloader
(which LibreEcho neither hosts nor links to a binary). The host-side installer
credits the upstream Amonet/mtkclient contributors, preserves `system_a`,
userdata and rollback by default, and records only LibreEcho-generated release
artifacts in its SBOM.

The unlock chain is the work of:

- **Roger Ortiz ([@R0rt1z2](https://github.com/R0rt1z2))**: Amonet exploit
  chains for Amazon Echo devices (<https://github.com/R0rt1z2/amonet>) and the
  kaeru LK-stage patch (<https://github.com/R0rt1z2/kaeru>).
- **k4y0z** (<https://github.com/k4y0z>): Amazon/MediaTek exploit and
  bootloader research.
- **Ilya Zhuravlev ([@xyzz](https://github.com/xyzz))**: the original Amonet
  MediaTek BootROM exploit (<https://github.com/xyzz/amonet>).
- **B. Kerler ([@bkerler](https://github.com/bkerler))**: mtkclient
  (<https://github.com/bkerler/mtkclient>).

Their work remains under its own licences and copyright notices.

## No endorsement

Amazon, Alexa, AirPlay, Apple, Android, MediaTek, and other names are trademarks
of their respective owners. They identify interoperability targets only.
