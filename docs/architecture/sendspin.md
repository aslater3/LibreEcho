# Sendspin integration architecture (LibreEcho ARM32)

Status: **design contract, not production evidence.** This document freezes the
input identity, the host source closure, the ownership boundary, and the
`LE_AUDIO_SINK/1` sink protocol for the Sendspin integration, which ships since
LibreEcho 0.14.5. It authorizes no build, image, or hardware claim. Every pin
below is an immutable commit or a SHA-256-verified archive; nothing here is
fetched from a moving tag at build or runtime.

## 1. Frozen upstream identity

All three protocol/SDK/oracle references are frozen to commits verified against
the live upstream repositories. A future bump changes this table, the Product
inventory (`build/inputs/public-inputs.json`), and the Platform source lock
together, in one coordinated change — they must never disagree.

| Role | Repository | Frozen ref (commit) | Archive SHA-256 |
| --- | --- | --- | --- |
| Protocol spec (1.0.0-rc2) | `Sendspin/spec` | `daf681a5ead313cde11ade933cbab71b1bc25b46` | `be5691660e8f5f9fb69ac02dc59a1f7345b5cc4ca0a7e50a04d5f16a0671a5a3` |
| C++ SDK | `Sendspin/sendspin-cpp` (`main`) | `c54293b2a069764f95c891d8bd13176f824b1c48` | `b4af3360b85b37294ba93c3f8449c39ea4e354c993680ea9a671e525f17cfe88` |
| Server conformance oracle (14.0.0) | `Sendspin/aiosendspin` | `76d2bddae4c6487fbb2a301d7a52d75acfbd50cc` | `f1f28a6111b5d1091ba1ca84f43999d7feb99b27f7ca981852a62366a3dbe2c9` |

The C++ SDK is a commit of its `main` branch. Encryption is mandatory there, and
the integration depends on that handshake and pairing surface (Noise `KKpsk2`,
`ChaChaPoly20-Poly1305`, CPACE-X25519 pairing).

The SDK names no spec version. The frozen spec is the latest tagged one whose
sections the SDK's sources cite under their current titles.

## 2. Host source closure and offline staging

The host build closure is the C++ SDK plus its transitive host dependencies. The
list below is the entire closure; Opus and the unused roles, the audio source
role (`SENDSPIN_ENABLE_SOURCE=OFF`) among them, are excluded, and the
ESP-IDF-only `esp_websocket_client` is not a host dependency.

| Dependency | Repository | Commit | Archive SHA-256 | In closure |
| --- | --- | --- | --- | --- |
| ArduinoJson | `bblanchon/ArduinoJson` | `77771d3c07668e01d8f52acb03910c1110bb373f` | `a67972572d05c8a3148449cb99e0968eda671c04da1c643b429f04cbb4b644ed` | yes |
| IXWebSocket | `machinezone/IXWebSocket` | `3d9c87b546f2eb9ac42f4f5d213ea0f191181fe7` | `40f9f7a95505427aa45352119c39cb407c15a2474ac2ee778d414a89887d3ff7` | yes (`USE_TLS=OFF`, `USE_ZLIB=OFF`) |
| micro-flac | `esphome-libs/micro-flac` | `1f105abac80a9d49b235effe9c1c9d8a0c1fcba5` | `cff087ce5c6176f8c47a5e285dec1d797f4fde84f934d3f0cabb308513fb5b7d` | yes |
| micro-ogg-demuxer | `esphome-libs/micro-ogg-demuxer` | `a7c095a33921fbc6126df7d7e6cdc3aeb8f9975d` | `f97af2a5580ff7a2f0488edb174652b81f82ddf280a4f2f6f0de143f60919058` | yes (micro-flac submodule `lib/micro-ogg-demuxer`) |
| noise-c | `esphome-libs/noise-c` | `e6c00142f34ce52d32ef24b9128410729c21a8fb` | `e81cd546b12a6e4c478ce1a151bae96e6a29c207b7c553447cc6f5a5a25d7ced` | yes (crypto/pairing, pure-C reference backend) |
| micro-opus / libopus | `esphome-libs/micro-opus` | (v0.6.2, excluded) | — | **no — `SENDSPIN_ENABLE_OPUS=OFF`** |

`noise-c` is built with the pure-C reference backend (`NOISE_USE_REFERENCE_BACKEND=1`,
`NOISE_USE_AES=0`, `NOISE_USE_LIBSODIUM=0`, OS RNG), so no libsodium/OpenSSL is
required on the target. `micro-opus` and its `lib/opus` submodule are excluded
by policy when freezing the formats (see §6) — a scope exclusion only, with no
licensing or patent conclusion asserted; the loader rejects any staged
`sendspin-*opus*` record.

**Licenses.** The SDK, micro-flac and micro-ogg-demuxer are Apache-2.0,
ArduinoJson and noise-c MIT, IXWebSocket BSD-3-Clause. Some of their source files
carry other authors' notices, all permissive: IXWebSocket embeds MIT, BSD-3-Clause
and zlib licensed code, noise-c an MIT licensed X25519 (Cryptography Research) and
Poly1305 code its authors offer as MIT or public domain. micro-flac is based on
Project Nayuki's FLAC decoder (MIT) but does not carry its notice, so
LibreEcho-Platform keeps the text. The player build (`build_sendspind.sh`) ships
each dependency's license text together with those notices.

**Offline staging.** The product build stages every source above with
`build/ci/fetch-public-deps.py`, which downloads each committed archive and
verifies its SHA-256 *before* extraction, then materializes pinned submodules the
same way. The CMake build consumes the staged trees through explicit
`FETCHCONTENT_SOURCE_DIR_ARDUINOJSON`, `FETCHCONTENT_SOURCE_DIR_IXWEBSOCKET`,
`FETCHCONTENT_SOURCE_DIR_MICRO_FLAC`, and `FETCHCONTENT_SOURCE_DIR_NOISE_C`
overrides, so `FetchContent` never reaches the network and never resolves a
`GIT_TAG`. An unset override or a digest mismatch fails the staging step closed.

A focused command,
`fetch-public-deps.py <inventory> --feature sendspin --output <dir>
[--archive-dir <cache>]`, stages only the pinned Sendspin closure — no unrelated
audio/model inputs and no libplist host tools. The downloader prefers `curl`,
falls back to `wget`, then to a bounded stdlib request, and a verified local
archive cache can be consumed through the same digest-checked path. Each source
is extracted into a private temp tree and atomically renamed into place; an
existing, non-identical destination fails closed rather than merging stale and
fresh files. The command writes a stage receipt recording, per source, the
declared archive digest, the *observed* archive digest, and the staged tree
content digest — a declared digest is never reported as verified unless it
matched the bytes actually staged.

### Target and runtime closure

The player is a C++20 process, linked fully static like the core daemons. Only the
adapter fixture, which proves the toolchain and the SDK, follows the dynamic glibc
ARMHF pattern of the AirPlay 2 companion. Three separate things must not be
conflated:

**Fixture-verified runtime closure (observed and enforced).** The LibreEcho
adapter fixture was cross-built for armhf and its ELF audited. Its dynamic
closure is the interpreter `/lib/ld-linux-armhf.so.3` plus `libm.so.6` and
`libc.so.6`; the C++ runtime (`libstdc++.so.6`, `libgcc_s.so.1`) is bound
**statically**, so it is *not* a dynamic dependency. The highest required
`GLIBC_*` symbol version is 2.38, within the reviewed runtime bound of 2.39. The
Platform source lock records this as `runtime_requirements.needed`, and both the
build (`build_sendspin.sh --elf-closure`, which writes an `elf-closure.json`
receipt) and `test_sdk_build.py` fail closed if a later build's `NEEDED` set or
interpreter diverges from the lock.

**Player closure (empty, enforced).** The player `libreecho-sendspind` has glibc,
`libstdc++` and `libgcc` bound in, so it needs no loader and no shared library
from the payload or the core image. `build_sendspind.sh` fails closed on a non-ARM
or non-`EXEC` ELF, a `PT_INTERP` program header or any `DT_NEEDED` entry. The lock
records this as `runtime_requirements.future_daemon`, a name from before the
player was built.

**Compile-input provenance (package identities pinned; consumer still open).**
Compilation headers and objects come from a *host-local* compile sysroot (an
armhf glibc-2.39 development sysroot such as an Ubuntu 24.04 rootfs exposing
`usr/arm-linux-gnueabihf`), not from the pinned runtime `.deb`s, which are
runtime-only and carry no headers. Compile-input provenance is separate from the
runtime symbol closure verified above. The materializer's *package identities*
(the amd64 cross compiler/binutils and the armhf cross development sysroot) are
now pinned by the authenticated lock described below; what remains explicitly
**open** is the consumer boundary — the build does not yet consume the staged
prefix and `runtime_requirements.compile_sysroot.pinned` stays `False`, so a
byte-identical rebuild is not yet reproducible end-to-end from the committed
inventory alone. The compile sysroot must be a usable `CMAKE_SYSROOT`; a partial
path such as `<root>/usr/arm-linux-gnueabihf` fails to link, and the build probes
this before configuring.

The Product repository now carries the authenticated compile-input lock
`build/inputs/armhf-cross-toolchain.lock.json` — 30 packages (the amd64 cross
compiler/binutils and the arch-independent armhf glibc-2.39 development
sysroot), each pinned by name, epoch-bearing version, architecture, URL, size,
SHA-256, and the authenticated upstream evidence (suite, `Packages` index
digest, signed `InRelease` digest, signing-key fingerprint). A stdlib
materializer/verifier, `build/ci/armhf_toolchain.py`, stages those archives
offline into a private prefix (`stage`), re-derives the expected full tree from
the archives (`verify`), and prints the consumer contract (`SYSROOT`,
`CROSS_PREFIX`, `LD_LIBRARY_PATH`). This does **not** change the Platform
consumer or the `runtime_requirements.compile_sysroot.pinned` flag: accepting
the staged prefix in `build_sendspin.sh` and flipping that flag remain a
separate, later gate. The amd64 host glibc and the host tools (`cmake`, `make`,
`python3`, `bash`, `tar`, `dpkg-deb`, `readelf`, `file`) stay unpinned host
dependencies, and no host independence is claimed. Every locked archive carries
a `data.tar.zst` member, so the materializer also needs **one** zstd decoder:
the Python >= 3.14 stdlib `compression.zstd`, the `zstandard` module, or the
`zstd` command-line tool on PATH. That decoder is a declared host dependency
(the lock records the three alternatives under
`host_requirements.zstd_backend`), not a pinned archive, so the pinned
compiler/binutils/sysroot identities above are unchanged and no host
independence is claimed.

### Patch inventory

The Sendspin closure carries **eleven ordered** reviewed patches, owned by
LibreEcho-Platform and applied in list order (0001, 0002, 0003, 0008, 0004, 0009, 0005,
0006, 0007, 0010, 0011) to the pinned SDK archive before the SDK tree is staged. They are
declared identically in the Platform source lock (`tools/mt8163-arm32/sendspin/SOURCE.lock`,
`patch_inventory.applied`), in this contract, and in the Product inventory
(`build/inputs/public-inputs.json`, the mirrored top-level `patch_inventory`
block). The three must never diverge: they carry the same files, SHA-256
digests, targets, pristine-archive anchors, and order. Each patch diffs the tree
its predecessors already patched (`0002` the `0001` tree, `0003` the
`0001`+`0002` tree, `0008` the tree all three patched, `0004` the tree all four
patched, `0009` that of all five, `0005` that of all six, `0006` that
of all seven, `0007` that of all eight, `0010` that of all nine, `0011` that
of all ten).

| Order | Patch | SHA-256 | Target | Pristine archive anchor |
| --- | --- | --- | --- | --- |
| 1 | `0001-stream-end-reason.patch` | `16dc85759bc9a1734c1d891a82c32e52536c2c352aa736620103c9511412bc14` | `identity::sdk` (`sendspin-sdk`) | `b4af3360b85b37294ba93c3f8449c39ea4e354c993680ea9a671e525f17cfe88` |
| 2 | `0002-stream-clear-boundary.patch` | `ca3e820fb0db260e35b26e3ef48680b47e67caa18d8ab04e90abc4eff64c84de` | `identity::sdk` (`sendspin-sdk`) | `b4af3360b85b37294ba93c3f8449c39ea4e354c993680ea9a671e525f17cfe88` |
| 3 | `0003-runtime-required-lead.patch` | `89dad2513a739109164935d35e16880d534147e8eabd44d65617c5f6dd4391c8` | `identity::sdk` (`sendspin-sdk`) | `b4af3360b85b37294ba93c3f8449c39ea4e354c993680ea9a671e525f17cfe88` |
| 4 | `0008-time-burst-min-interval.patch` | `f1ae7e5a535caf0802894317de2e60c613e3601baac4fa89b3b063ca4cb2db4f` | `identity::sdk` (`sendspin-sdk`) | `b4af3360b85b37294ba93c3f8449c39ea4e354c993680ea9a671e525f17cfe88` |
| 5 | `0004-sync-stats.patch` | `2c7b246e562677ff7c42b967c266507c1f7519eb2008112d9094b535e0a8f573` | `identity::sdk` (`sendspin-sdk`) | `b4af3360b85b37294ba93c3f8449c39ea4e354c993680ea9a671e525f17cfe88` |
| 6 | `0009-start-silence.patch` | `4f6959a39948da245e726d9d05e206ebf55d749a1fc7f2be523b02d044d9b6a9` | `identity::sdk` (`sendspin-sdk`) | `b4af3360b85b37294ba93c3f8449c39ea4e354c993680ea9a671e525f17cfe88` |
| 7 | `0005-start-alignment.patch` | `836f3927e2b5a9578a0e003908efb01118aa35a7ba525de7b9774867f99b721c` | `identity::sdk` (`sendspin-sdk`) | `b4af3360b85b37294ba93c3f8449c39ea4e354c993680ea9a671e525f17cfe88` |
| 8 | `0006-fractional-resampler.patch` | `991d6c1c4f6d71ba28c4454ca37dfd977fd66d763e846bbc745209c126f4e1cc` | `identity::sdk` (`sendspin-sdk`) | `b4af3360b85b37294ba93c3f8449c39ea4e354c993680ea9a671e525f17cfe88` |
| 9 | `0007-continuous-soft-sync.patch` | `415f3067a121806781e59c02b1dad46e3f4fd56d24c0feb4c953466cf2cdc386` | `identity::sdk` (`sendspin-sdk`) | `b4af3360b85b37294ba93c3f8449c39ea4e354c993680ea9a671e525f17cfe88` |
| 10 | `0010-output-latency-steps.patch` | `c4eeede62bb73b30eaba2ebbc9b9efad54ce8a2ccf8e67c3b3f17bd3e50263d2` | `identity::sdk` (`sendspin-sdk`) | `b4af3360b85b37294ba93c3f8449c39ea4e354c993680ea9a671e525f17cfe88` |
| 11 | `0011-older-servers.patch` | `c3a5355ad201772531cac35c69f032e437efca36a64df2452373ccee341a3c89` | `identity::sdk` (`sendspin-sdk`) | `b4af3360b85b37294ba93c3f8449c39ea4e354c993680ea9a671e525f17cfe88` |

The patch bytes are owned by the **Platform** repository
(`tools/mt8163-arm32/sendspin/patches/`), not the Product repository. **Every**
Product staging route that declares these patches consumes them only through an
**explicit**, authenticated Platform-owned patch directory and lock —
`fetch-public-deps.py [--feature sendspin] --patch-dir <dir> --source-lock <lock>`
(or the `patch_dir=`/`lock=` arguments of `stage_sendspin`/`stage`); there is no
implicit default, no owner `None` back-compat, and no arbitrary checkout is
consulted. A whole-inventory run (the release workflow's `--output` route with no
`--feature`) fails closed *before* creating its output path when the inventory
declares patches but the lock or patch directory is absent, so it can never stage
a pristine tree under an inventory that declares the patch applied.

Before any source is materialized the lane: validates that the Product mirror and
the Platform lock agree on the exact Platform `owner`; enumerates the patch
directory **closed** (every entry — including dotfiles, subdirectories and
symlinks — must be one of the declared bare `*.patch` regular files); reads each
patch's bytes **once** through a no-follow descriptor and checks them against the
declared digest; requires each target to map to a staged source and to match that
source's pinned archive anchor; and requires every diff header to stay inside the
target tree. The **frozen, digest-verified bytes** — never a re-opened mutable
path — are then applied, in declared order and exactly once, to a **freshly
archive-derived** tree, from the same buffer the receipt records, so a concurrent
swap in the patch directory after validation cannot change what is applied. The
assembled tree (parent plus every submodule) is then confined-checked before
publication: a digest-pinned patch that smuggles an escaping symlink body (a git
`new file mode 120000` diff) or a setuid/setgid/special entry is refused. The
stage receipt's tree content digests are computed **after** every patch (and
submodule) lands, and repeated staging is idempotent.

Any future patch — or any change to these — must move the lock, this contract,
and the Product inventory mirror together in one coordinated change, and patch
ownership stays with LibreEcho-Platform. A tree that is not the archive plus
exactly this ordered patch list is refused; the pinned archive `b4af3360…` and
its SHA-256 are unchanged.

Staged identity is the mode-aware tree digest the Platform verifier computes.
The patched SDK tree digest is
`992219cc4a153ef18aa3c2e66171b76c6e686cea1e26164a09e2f731602c93e7` (277 files),
and the pinned archive `b4af3360…` is unchanged. Both the Product materializer
and the Platform verifier extract with `tarfile` `filter="data"`, which keeps
the stored member permissions (it clears only setuid/setgid/sticky and
group/other write bits) and applies them with an explicit `chmod`, so this
digest is **umask-independent**: stored executable bits survive extraction
instead of being normalised away (a `0755` member stays `0755`), and unlike a
`tar` CLI extraction, no member mode is masked by the process umask — after
which the mode-aware digest would be spuriously different.

## 3. Ownership boundary

| Owner | Responsibility |
| --- | --- |
| LibreEcho-UI | Native **C++20 companion** that links the staged SDK, owns the client session, pairing/identity persistence, and the `LE_AUDIO_SINK/1` **sink client**. |
| LibreEcho-Platform | The **C99 shared audio engine** remains the **sole ALSA owner**, and the `LE_AUDIO_SINK/1` **sink worker** that feeds it. Platform also owns the source lock `tools/mt8163-arm32/sendspin/SOURCE.lock`. |
| LibreEcho (product) | This contract, the pinned input inventory, and cross-repository coordination. |

The SDK **owns** decode, buffering, scheduling, and drift correction. LibreEcho
runs **no second servo**: the shared engine is a passive, clock-exact sink. If
the engine ran its own resampling/drift control it would fight the SDK's
corrections and both would drift. The engine reports true DAC-finish time and
does nothing else to the timeline.

## 4. `LE_AUDIO_SINK/1` sink contract

The C++ companion and the C99 engine do not share address space. They exchange a
versioned, bounded, explicitly-serialized protocol over a Unix domain socket.

### 4.1 Transport

- **Endpoint:** `/run/libreecho-audio/sendspin.sock`.
- **Type:** bounded Unix `SOCK_SEQPACKET` — message boundaries preserved, no
  stream reassembly, backpressure inherent. Datagram size bounds the frame.
- The sink worker (Platform) defines the canonical header layout. Both sides
  parse the header explicitly; **no C structs are cast onto the wire, and no
  compiler padding or host endianness leaks**. Every integer is serialized
  **little endian** by explicit byte packing.

### 4.2 Message types

- `DATA` — one PCM period of interleaved S16 stereo frames. **Maximum one audio
  period per DATA message.**
- `PROGRESS` — playback progress feedback from the engine.
- `FINISH` — the stream reached physical drain.
- `RESET` — fence and discard an unsent generation.

### 4.3 Counters (all distinct, all 64-bit)

Every message carries four independent unsigned 64-bit counters. They are
**distinct quantities** and must never be conflated:

1. **epoch** — the session incarnation; bumped on re-handshake or device reset.
2. **generation** — the logical stream within an epoch; bumped on `RESET`.
3. **seq** — the per-message sequence number within a generation.
4. **cumulative counters** — three separate running totals, each 64-bit and
   monotonic within a generation:
   - **accepted** — frames admitted by the engine,
   - **submitted** — frames handed to ALSA,
   - **played** — frames confirmed finished at the DAC.

### 4.4 Buffer capacity and framing

- Engine-side capacity is **two 2048-frame periods**.
- `DATA` carries **at most one period** (2048 frames), so the producer can never
  overrun a two-period ring in a single message.
- The SDK write callback returns the number of **acknowledged bytes**, and that
  value **must be a multiple of 4** (one S16 stereo frame), so the caller never
  advances the stream by a partial frame.

### 4.5 `PROGRESS` semantics

`PROGRESS` reports an **exactly-once delta** since the previous `PROGRESS` and a
**future monotonic DAC-finish estimate**. The finish estimate is the projected
local timestamp at which the already-submitted frames *will* have physically
played — it is **not** the enqueue time, and it never moves backwards within a
generation. Reporting enqueue time (or a non-monotonic estimate) would corrupt
the SDK's sync math and is a contract violation. The estimate is on the engine's
clock, `CLOCK_MONOTONIC`, which NTP adjusts, while the SDK keeps time on
`CLOCK_MONOTONIC_RAW`; the companion measures the offset between the two anew for
every estimate it hands to the SDK.

### 4.6 `FINISH` and `RESET`

- `FINISH` is emitted only after **physical drain** of the generation, not when
  the last message is queued.
- `RESET` fences the **unsent** generation — it discards frames that have not yet
  been submitted, and does **not** flush already-submitted/played PCM. The engine
  completes what it has accepted to the DAC boundary, then binds to the new
  generation.

## 5. Feature packaging

- The existing **AirPlay2 support is a physical feature and is unchanged**.
- Sendspin is a **new, independent logical feature**, **default-off**. Enabling it
  does not alter, replace, or gate AirPlay2, and disabling it leaves AirPlay2
  untouched. The two share the C99 engine as the sole ALSA owner but have no
  ordering dependency.

## 6. Format freeze

- 48 kHz, stereo, signed 16-bit. The player offers a server **FLAC** first and
  **PCM** (little endian) as the fallback. The SDK decodes FLAC with micro-flac, so
  the sink only ever carries PCM.
- **Opus and every unused role are off** (`SENDSPIN_ENABLE_OPUS=OFF`,
  `SENDSPIN_ENABLE_SOURCE=OFF`; controller, metadata, color, artwork, and
  visualizer roles excluded). This keeps the
  closure minimal (a policy exclusion; no licensing conclusion is asserted).

## 7. Security posture

- Production requires the **strict encrypted** handshake. There is **no fallback**
  to legacy `client/hello` and no "allow non-compliant clients" path in the
  integration.
- A server has to be **paired** before it can play, unless the owner turns on
  **Play without pairing**, which is off by default. Then any server on the network
  can play. Its connection is still encrypted, but with a published key that
  authenticates nobody.
- Identity/pairing material is generated device-local; no key or pairing secret
  is ever committed or uploaded (the device-local runtime import contract stays
  in force).

## 8. Validation ladder

This document is a contract, not evidence. Ordered gates, each producing its own
evidence before the next:

1. Product: `test_sendspin_inputs.py` — pin/identity/closure contract (host-only).
2. Platform: `SOURCE.lock` digest agreement and offline staging digest check.
3. UI: host C++20 build of the companion against staged sources.
4. Cross-repo: session wiring against the aiosendspin oracle, host-only.
5. Image + hardware: requires explicit authorization.

**No production-ready claim is made here.** What was checked on hardware is in the
release notes, for the first time in those of 0.14.5
([`release/radar-puffin-v0.14.5.md`](../../release/radar-puffin-v0.14.5.md)).
