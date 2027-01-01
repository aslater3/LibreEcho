#!/usr/bin/env bash
# Build one immutable, verified ARM32 recovery image.
#
# All active inputs and generated artifacts live below pipeline/.  A successful
# build publishes only a pointer in out/CURRENT; flash.sh refuses every image
# that is not reachable through that pointer and independently re-verifies it.
set -euo pipefail

PIPELINE="$(cd -- "$(dirname -- "$0")" && pwd -P)"
BUILD_ROOT_INPUT="${LIBREECHO_BUILD_ROOT:?ERROR: set LIBREECHO_BUILD_ROOT to an external build-state directory}"
mkdir -p "$BUILD_ROOT_INPUT"
BUILD_ROOT="$(cd -- "$BUILD_ROOT_INPUT" && pwd -P)"
WORK_ROOT="$BUILD_ROOT/work"
GENERATED_ROOT="$BUILD_ROOT/generated"
COMPONENT_TIMING_FILE="$GENERATED_ROOT/component-timing.log"
COMPONENT_IDENTITY_FILE="$GENERATED_ROOT/component-identities.log"
OUT="$BUILD_ROOT/out"
RUNS="$OUT/runs"
COMPONENT_CACHE_ROOT="${LIBREECHO_COMPONENT_CACHE_ROOT:-$BUILD_ROOT/component-cache}"
REUSE_COMPONENT_CACHE="${LIBREECHO_REUSE_COMPONENT_CACHE:-0}"
CACHE_TOOL="$PIPELINE/component-cache.py"
PRIVATE_ROOT="${LIBREECHO_PRIVATE_ROOT:?ERROR: set LIBREECHO_PRIVATE_ROOT outside the Git repository}"
mkdir -p "$WORK_ROOT" "$GENERATED_ROOT" "$RUNS" "$PRIVATE_ROOT"
[[ "$REUSE_COMPONENT_CACHE" == 0 || "$REUSE_COMPONENT_CACHE" == 1 ]] || {
  echo "ERROR: LIBREECHO_REUSE_COMPONENT_CACHE must be 0 or 1" >&2
  exit 1
}
[[ -f "$CACHE_TOOL" && ! -L "$CACHE_TOOL" ]] || {
  echo "ERROR: component cache tool is missing: $CACHE_TOOL" >&2
  exit 1
}
chmod 0700 "$PRIVATE_ROOT"
# Tooling packagers use this interface for generated work and the common
# payload packager.  The runtime root is external; only the reviewed helper is
# projected into it.
ln -sfn -- "$PIPELINE/package_feature_payload.sh" "$BUILD_ROOT/package_feature_payload.sh"
export LIBREECHO_PIPELINE_ROOT="$BUILD_ROOT"
IMAGE_PROFILE="${LIBREECHO_IMAGE_PROFILE:-development}"
# --profile is parsed after this default, so the service profile is re-derived
# once the effective image profile is known unless one was named explicitly.
SERVICE_PROFILE_EXPLICIT=0
if [[ -n "${LIBREECHO_SERVICE_PROFILE+x}" ]]; then
  SERVICE_PROFILE="$LIBREECHO_SERVICE_PROFILE"
  SERVICE_PROFILE_EXPLICIT=1
fi
FEATURE_POLICY="${LIBREECHO_FEATURE_POLICY:-preserve}"
UPDATE_CHANNEL="${LIBREECHO_UPDATE_CHANNEL:-dev}"
KERNEL_SRC_INPUT="${LIBREECHO_KERNEL_SRC:?ERROR: set LIBREECHO_KERNEL_SRC explicitly}"
[[ -d "$KERNEL_SRC_INPUT" ]] || { echo "ERROR: kernel source directory not found: $KERNEL_SRC_INPUT" >&2; exit 1; }
KERNEL_SRC="$(cd -- "$KERNEL_SRC_INPUT" && pwd -P)"
TOOLING_SRC_INPUT="${LIBREECHO_TOOLING_SRC:?ERROR: set LIBREECHO_TOOLING_SRC explicitly}"
[[ -d "$TOOLING_SRC_INPUT" ]] || { echo "ERROR: tooling source directory not found: $TOOLING_SRC_INPUT" >&2; exit 1; }
TOOLING_SRC="$(cd -- "$TOOLING_SRC_INPUT" && pwd -P)"
# TOOLS_DIR and every path derived from it are target-scoped, so they are set
# after the descriptor is resolved (see the KERNEL_ARCH block).
TOOLS_DIR=
KERNEL_OUT_INPUT="${LIBREECHO_KERNEL_OUT:?ERROR: set LIBREECHO_KERNEL_OUT explicitly outside source trees}"
mkdir -p "$KERNEL_OUT_INPUT"
KERNEL_OUT="$(cd -- "$KERNEL_OUT_INPUT" && pwd -P)"
INPUTS="${LIBREECHO_INPUTS_ROOT:-$PIPELINE/inputs}"
CONNECTIVITY_HELPERS="$GENERATED_ROOT/connectivity-helpers"
BUSYBOX_SOURCE_ARCHIVE="${LIBREECHO_BUSYBOX_SOURCE_ARCHIVE:?ERROR: set LIBREECHO_BUSYBOX_SOURCE_ARCHIVE explicitly}"
MUSL_SOURCE_ARCHIVE="${LIBREECHO_MUSL_SOURCE_ARCHIVE:?ERROR: set LIBREECHO_MUSL_SOURCE_ARCHIVE explicitly}"
WPA_SOURCE_ARCHIVE="${LIBREECHO_WPA_SUPPLICANT_SOURCE_ARCHIVE:?ERROR: set LIBREECHO_WPA_SUPPLICANT_SOURCE_ARCHIVE explicitly}"
LIBNL_SOURCE_ARCHIVE="${LIBREECHO_LIBNL_SOURCE_ARCHIVE:?ERROR: set LIBREECHO_LIBNL_SOURCE_ARCHIVE explicitly}"
WIRELESS_TOOLS_SOURCE_ARCHIVE="${LIBREECHO_WIRELESS_TOOLS_SOURCE_ARCHIVE:?ERROR: set LIBREECHO_WIRELESS_TOOLS_SOURCE_ARCHIVE explicitly}"
WIRELESS_REGDB_SOURCE_ARCHIVE="${LIBREECHO_WIRELESS_REGDB_SOURCE_ARCHIVE:?ERROR: set LIBREECHO_WIRELESS_REGDB_SOURCE_ARCHIVE explicitly}"
LIBSODIUM_SOURCE_ARCHIVE="${LIBREECHO_LIBSODIUM_SOURCE_ARCHIVE:?ERROR: set LIBREECHO_LIBSODIUM_SOURCE_ARCHIVE explicitly}"
MUSL_CROSS_PREFIX="${LIBREECHO_MUSL_CROSS_PREFIX:?ERROR: set LIBREECHO_MUSL_CROSS_PREFIX explicitly}"
BUSYBOX_OUTPUT="$GENERATED_ROOT/busybox-1.37.0"
MUSL_OUTPUT="$GENERATED_ROOT/musl-1.2.5"
MUSL_LOADER="$MUSL_OUTPUT/ld-musl-armhf.so.1"
WPA_OUTPUT="$GENERATED_ROOT/wpa_supplicant-2.10"
WPA_SUPPLICANT="$WPA_OUTPUT/wpa_supplicant"
WIFI_CONFIG="${WIFI_CONFIG:-$PRIVATE_ROOT/wpa_supplicant.conf}"
CROSS="${CROSS:-/usr/bin/arm-linux-gnueabihf-}"
AUDIO_CC="${AUDIO_CC:-${MUSL_CROSS_PREFIX}gcc}"
AUDIO_TOOLS_DIR="$GENERATED_ROOT/audio-tools"
WIRELESS_TOOLS_OUTPUT="$GENERATED_ROOT/wireless-tools"
WIRELESS_REGDB_OUTPUT="$GENERATED_ROOT/wireless-regdb"
LIBSODIUM_OUTPUT="$GENERATED_ROOT/libsodium-1.0.18"
AIRPLAY_SYSROOT="${LIBREECHO_AIRPLAY_SYSROOT:?ERROR: set LIBREECHO_AIRPLAY_SYSROOT explicitly}"
if [[ -n "${LIBREECHO_AIRPLAY_CXX:-}" ]]; then
  AIRPLAY_CXX="$LIBREECHO_AIRPLAY_CXX"
elif [[ -x /usr/bin/arm-linux-gnueabihf-g++ ]]; then
  AIRPLAY_CXX=/usr/bin/arm-linux-gnueabihf-g++
else
  # The pinned AirPlay sources are C; use the target C driver when this host
  # lacks a separate ARMHF C++ driver.  A real g++ is preferred whenever it is
  # installed, and CI can pin LIBREECHO_AIRPLAY_CXX explicitly.
  AIRPLAY_CXX=/usr/bin/arm-linux-gnueabihf-gcc
fi
AIRPLAY_COMPILER_PATH="${LIBREECHO_AIRPLAY_COMPILER_PATH:-}"
AIRPLAY_HOST_BIN="$INPUTS/host-tools/bin"
AIRPLAY_HOST_LIB="$INPUTS/host-tools/lib"
AIRPLAY_PLISTUTIL="$AIRPLAY_HOST_BIN/plistutil"
AIRPLAY_ALSA_DATA="${LIBREECHO_AIRPLAY_ALSA_DATA:-/usr/share/alsa}"
AIRPLAY_TINYALSA_ARCHIVE="$INPUTS/tinyalsa-e43025bbf702eb7dd8edd48c1eb50530c60f1de8.tar.gz"
# The shared mDNS discovery runtime is a boot-contained dependency, not a
# feature payload: Home Assistant discovery must work without an AirPlay
# installation.  The hosted pipeline builds it from the exact package lock and
# independently verifies it. When these roots are not supplied, build.sh builds
# the runtime itself from the same lock through ci/build-mdns-runtime.sh.
MDNS_RUNTIME_ROOT="${LIBREECHO_MDNS_RUNTIME_ROOT:-}"
MDNS_RUNTIME_SOURCE_MAP="${LIBREECHO_MDNS_RUNTIME_SOURCE_MAP:-}"
MDNS_RUNTIME_MANIFEST_SHA256="${LIBREECHO_MDNS_RUNTIME_MANIFEST_SHA256:-}"
MDNS_PACKAGE_ARCHIVES="${LIBREECHO_MDNS_PACKAGE_ARCHIVES:-}"
MDNS_RUNTIME_LOCK="$PIPELINE/inputs/mdns-packages.lock.json"
MDNS_RUNTIME_SOURCE_OFFERS="$PIPELINE/inputs/mdns-source-offers.json"
# Without a caller-supplied verified runtime, build one from the same package
# lock the hosted pipeline uses. A partial caller set is refused: a runtime
# root, its provenance record and its manifest identity only mean something as
# one triple.
if [[ -z "$MDNS_RUNTIME_ROOT" && -z "$MDNS_RUNTIME_SOURCE_MAP" && \
      -z "$MDNS_RUNTIME_MANIFEST_SHA256" ]]; then
  echo "=== building the shared mDNS discovery runtime ==="
  LIBREECHO_TOOLING_SRC="$TOOLING_SRC/tools" \
    LIBREECHO_MDNS_PACKAGE_ARCHIVES="$MDNS_PACKAGE_ARCHIVES" \
    "$PIPELINE/ci/build-mdns-runtime.sh" "$BUILD_ROOT/mdns-runtime" \
    | tee "$GENERATED_ROOT/mdns-runtime-build.log"
  # outputs.env sets the three LIBREECHO_MDNS_* variables for this shell.
  . "$BUILD_ROOT/mdns-runtime/outputs.env"
  MDNS_RUNTIME_ROOT="$LIBREECHO_MDNS_RUNTIME_ROOT"
  MDNS_RUNTIME_SOURCE_MAP="$LIBREECHO_MDNS_RUNTIME_SOURCE_MAP"
  MDNS_RUNTIME_MANIFEST_SHA256="$LIBREECHO_MDNS_RUNTIME_MANIFEST_SHA256"
elif [[ -z "$MDNS_RUNTIME_ROOT" || -z "$MDNS_RUNTIME_SOURCE_MAP" || \
        -z "$MDNS_RUNTIME_MANIFEST_SHA256" ]]; then
  echo "ERROR: set LIBREECHO_MDNS_RUNTIME_ROOT, LIBREECHO_MDNS_RUNTIME_SOURCE_MAP and LIBREECHO_MDNS_RUNTIME_MANIFEST_SHA256 together, or none to build the runtime" >&2
  exit 1
fi
UI_SOURCE="${LIBREECHO_UI_SRC:?ERROR: set LIBREECHO_UI_SRC explicitly}"
UI_CROSS="${LIBREECHO_UI_CROSS:-/usr/bin/arm-linux-gnueabihf-}"
CORE_RUNTIME_SYSROOT="${LIBREECHO_CORE_RUNTIME_SYSROOT:?ERROR: set exact ARMHF glibc sysroot}"
CORE_GCC_LIBDIR="${LIBREECHO_CORE_GCC_LIBDIR:?ERROR: set exact ARMHF GCC runtime directory}"
# HTTPS is a shipped production capability, so the production UI bundle links
# the pinned ARM32 Mbed TLS prefix instead of the stub TLS implementation that
# let the Web UI advertise an HTTPS toggle which could never listen
# (LibreEcho-UI#250).  The source archive is a reviewed public input; the
# mbedtls-arm32 component block below independently validates it against the
# Platform source lock, and the build interpreter is the pinned wheel closure
# the release workflow installs outside the source trees.
MBEDTLS_SOURCE_ARCHIVE="${LIBREECHO_MBEDTLS_SOURCE_ARCHIVE:?ERROR: set LIBREECHO_MBEDTLS_SOURCE_ARCHIVE explicitly}"
MBEDTLS_BUILD_PYTHON="${LIBREECHO_MBEDTLS_BUILD_PYTHON:?ERROR: set LIBREECHO_MBEDTLS_BUILD_PYTHON explicitly}"
# The bundle builds its own source-locked Opus stack, not a caller-certified prefix.
OPUS_ARCHIVES_DIR="${LIBREECHO_OPUS_ARCHIVES_DIR:?ERROR: set LIBREECHO_OPUS_ARCHIVES_DIR explicitly}"
SHERPA_SOURCE=
SHERPA_PREFIX=
ORT_BUILD=
ORT_PREFIX=
ESPEAK_SOURCE=
FLITE_SOURCE=
SPEEX_PREFIX=
SOURCE_OFFER_INPUTS=
ASSEMBLE_SOURCE_OFFERS="$PIPELINE/assemble-release-source-offers.sh"
TTS_NORTHERN_MALE_MODEL="${LIBREECHO_TTS_NORTHERN_MALE_MODEL:-}"
TTS_FEMALE_MODEL="${LIBREECHO_TTS_FEMALE_MODEL:-}"
TTS_TOKENS="${LIBREECHO_TTS_TOKENS:-}"
TTS_ESPEAK_DATA="${LIBREECHO_TTS_ESPEAK_DATA:-}"
WAKE_ET_SOURCE="${LIBREECHO_WAKE_ET_SOURCE:-}"
WAKE_ET_PREFIX=
WAKE_SPEEX_PREFIX="${LIBREECHO_WAKE_SPEEX_PREFIX:-$GENERATED_ROOT/speexdsp-arm32}"
WAKE_SPEEX_ARCHIVE="$INPUTS/speexdsp-SpeexDSP-1.2.1.tar.gz"
WAKE_MEL_MODEL="$INPUTS/melspectrogram.onnx"
WAKE_EMBEDDING_MODEL="$INPUTS/embedding_model.onnx"
WAKE_CLASSIFIER_MODEL="$INPUTS/alexa_v0.1.onnx"
# ExecuTorch feature programs exported from the two ONNX feature models above by
# tools/wakeword/export_executorch.py; reviewed and vendored by digest.
WAKE_PTE_DIR="$INPUTS/wakeword-executorch"
WAKE_TFLM_SOURCE="${LIBREECHO_WAKE_TFLM_SOURCE:-$INPUTS/tflite-micro-source}"
WAKE_TFLM_FLATBUFFERS_SOURCE="${LIBREECHO_WAKE_TFLM_FLATBUFFERS_SOURCE:-$INPUTS/flatbuffers-source}"
WAKE_TFLM_KISSFFT_SOURCE="${LIBREECHO_WAKE_TFLM_KISSFFT_SOURCE:-$INPUTS/kissfft-source}"
WAKE_TFLM_PRINTF_SOURCE="${LIBREECHO_WAKE_TFLM_PRINTF_SOURCE:-$INPUTS/eyalroz-printf-source}"
WAKE_TFLM_MODELS_ROOT="${LIBREECHO_WAKE_MWW_MODELS:-$INPUTS/micro-wake-word-models-source/models/v2}"
WAKE_TFLM_PREFIX=
STT_MODEL_ROOT="${LIBREECHO_STT_MODEL_ROOT:-}"
STT_ENCODER="$STT_MODEL_ROOT/encoder-epoch-99-avg-1.int8.onnx"
STT_DECODER="$STT_MODEL_ROOT/decoder-epoch-99-avg-1.int8.onnx"
STT_JOINER="$STT_MODEL_ROOT/joiner-epoch-99-avg-1.int8.onnx"
STT_TOKENS="$STT_MODEL_ROOT/tokens.txt"
STT_MODEL_LICENSE="$STT_MODEL_ROOT/README.md"
ASSISTANT_CURL_SOURCE="$INPUTS/curl-8.21.0.tar.xz"
ASSISTANT_CA_BUNDLE="$INPUTS/ca-certificates-20260601.crt"
ASSISTANT_CA_COPYRIGHT="$INPUTS/ca-certificates-20260601.copyright"
SSH_ENABLED="${LIBREECHO_SSH_ENABLED:-0}"
JOBS="${JOBS:-$(nproc)}"
OTA_SIGNING_KEY="${LIBREECHO_OTA_SIGNING_KEY:-$PRIVATE_ROOT/ota-signing-key.hex}"
OTA_SIGNING_MODE="${LIBREECHO_OTA_SIGNING_MODE:-}"
# Release workflow dispatches pass v2 explicitly. Local builds which do not
# name a format retain the v1 bridge fallback. v2 uses the verified prior
# release catalog; no Product-side compatibility fields are invented here.
# The default is resolved after the target's kernel arch is known: the ARM64
# Lidar target only ships v3 signed OTA images, ARM32 keeps the v1 bridge.
OTA_FORMAT="${LIBREECHO_OTA_FORMAT:-}"
OTA_RELEASE="${LIBREECHO_OTA_RELEASE:-}"
OTA_TARGET_RELEASE_TAG="${LIBREECHO_TARGET_RELEASE_TAG:-}"
OTA_EXPECTED_PUBLIC_KEY_SHA256="${LIBREECHO_OTA_EXPECTED_PUBLIC_KEY_SHA256:-}"
OTA_SODIUM_ROOT="$LIBSODIUM_OUTPUT"
OTA_SODIUM_A="$OTA_SODIUM_ROOT/lib/libsodium.a"
OTA_MUSL_NATIVE_ROOT="${LIBREECHO_OTA_MUSL_NATIVE_ROOT:?ERROR: set LIBREECHO_OTA_MUSL_NATIVE_ROOT explicitly}"
OTA_MUSL_SYSROOT="${LIBREECHO_OTA_MUSL_SYSROOT:?ERROR: set LIBREECHO_OTA_MUSL_SYSROOT explicitly}"
OTA_MUSL_CC="$OTA_MUSL_NATIVE_ROOT/usr/bin/armv7-alpine-linux-musleabihf-gcc"
OTA_MUSL_GCC_LIBEXEC="$(
  cc1="$($OTA_MUSL_CC -print-prog-name=cc1)"
  cd -- "$(dirname -- "$cc1")" && pwd -P
)"
OTA_MUSL_TARGET_GCC_LIB="$(
  libgcc="$($OTA_MUSL_CC -print-libgcc-file-name)"
  cd -- "$(dirname -- "$libgcc")" && pwd -P
)"
ADBD_SOURCE="${LIBREECHO_ADBD_SOURCE:?ERROR: set LIBREECHO_ADBD_SOURCE to a clean pinned AOSP system/core checkout}"
ADBD_KERNEL_HEADERS="${LIBREECHO_ADBD_KERNEL_HEADERS:?ERROR: set LIBREECHO_ADBD_KERNEL_HEADERS to an exported Linux UAPI tree}"
KERNEL_ZIMAGE_OVERRIDE="${LIBREECHO_KERNEL_ZIMAGE_OVERRIDE:-}"
KERNEL_ZIMAGE_OVERRIDE_SHA256="${LIBREECHO_KERNEL_ZIMAGE_OVERRIDE_SHA256:-}"
KERNEL_SYSTEM_MAP_OVERRIDE="${LIBREECHO_KERNEL_SYSTEM_MAP_OVERRIDE:-}"
KERNEL_SYSTEM_MAP_OVERRIDE_SHA256="${LIBREECHO_KERNEL_SYSTEM_MAP_OVERRIDE_SHA256:-}"
AIRPLAY_PAYLOAD_OVERRIDE="${LIBREECHO_AIRPLAY_PAYLOAD_OVERRIDE:-}"
AIRPLAY_MANIFEST_OVERRIDE="${LIBREECHO_AIRPLAY_MANIFEST_OVERRIDE:-}"
ASSISTANT_PAYLOAD_OVERRIDE="${LIBREECHO_ASSISTANT_PAYLOAD_OVERRIDE:-}"
ASSISTANT_MANIFEST_OVERRIDE="${LIBREECHO_ASSISTANT_MANIFEST_OVERRIDE:-}"
TTS_PAYLOAD_OVERRIDE="${LIBREECHO_TTS_PAYLOAD_OVERRIDE:-}"
TTS_MANIFEST_OVERRIDE="${LIBREECHO_TTS_MANIFEST_OVERRIDE:-}"
WAKEWORD_PAYLOAD_OVERRIDE="${LIBREECHO_WAKEWORD_PAYLOAD_OVERRIDE:-}"
WAKEWORD_MANIFEST_OVERRIDE="${LIBREECHO_WAKEWORD_MANIFEST_OVERRIDE:-}"
STT_PAYLOAD_OVERRIDE="${LIBREECHO_STT_PAYLOAD_OVERRIDE:-}"
STT_MANIFEST_OVERRIDE="${LIBREECHO_STT_MANIFEST_OVERRIDE:-}"
PUBLIC_RELEASE_MODE="${LIBREECHO_PUBLIC_RELEASE:-0}"
# The source-offer assembler and the production userdata tree are produced by
# maintainer-private tooling that is not part of this repository, so the
# private lane needs an explicit opt-out to build from public sources alone.
SOURCE_OFFERS_MODE="${LIBREECHO_SOURCE_OFFERS:-}"
PRODUCT_SRC="${LIBREECHO_PRODUCT_SRC:-}"
product_head=
product_state=not-applicable
product_diffsha=

source_state_sha256() {
  local repository=$1

  {
    git -C "$repository" diff --binary --full-index HEAD
    while IFS= read -r -d '' relative; do
      printf '\0untracked:%s\0' "$relative"
      sha256sum "$repository/$relative" | awk '{print $1}'
    done < <(
      git -C "$repository" ls-files --others --exclude-standard -z |
        LC_ALL=C sort -z
    )
  } | sha256sum | awk '{print $1}'
}

component_cache_key() {
  local component=$1
  shift
  python3 -B "$CACHE_TOOL" key --component "$component" "$@"
}

record_component_identity() {
  local identity=$1 digest=$2
  [[ "$identity" =~ ^[A-Za-z0-9][A-Za-z0-9_.-]*$ &&
     "$digest" =~ ^[0-9a-f]{64}$ ]] || {
    echo "ERROR: invalid component identity record: $identity" >&2
    exit 1
  }
  printf 'identity=%s sha256=%s\n' "$identity" "$digest" \
    >>"$COMPONENT_IDENTITY_FILE"
}

component_cache_restore() {
  local component=$1 key=$2 destination=$3 rc
  COMPONENT_STARTED_MS["$component"]="$(date +%s%3N)"
  if [[ "$REUSE_COMPONENT_CACHE" != 1 ]]; then
    printf 'component_cache_miss=%s\n' "$component"
    return 1
  fi
  if python3 -B "$CACHE_TOOL" restore \
      --cache-root "$COMPONENT_CACHE_ROOT" --component "$component" \
      --key "$key" --destination "$destination"; then
    printf 'component_cache_hit=%s\n' "$component"
    return 0
  else
    rc=$?
    if [[ "$rc" == 3 ]]; then
      printf 'component_cache_miss=%s\n' "$component"
      return 1
    fi
    echo "ERROR: component cache verification failed for $component" >&2
    exit "$rc"
  fi
}

component_cache_store() {
  local component=$1 key=$2 source=$3
  python3 -B "$CACHE_TOOL" store \
    --cache-root "$COMPONENT_CACHE_ROOT" --component "$component" \
    --key "$key" --source "$source"
  printf 'component_cache_rebuilt=%s\n' "$component"
}

component_materialize() {
  local component=$1 key=$2 status=$3 source=$4 destination=$5 started finished
  python3 -B "$CACHE_TOOL" materialize \
    --component "$component" --key "$key" --status "$status" \
    --source "$source" --destination "$destination" --manifest "$COMPONENTS_MANIFEST"
  finished="$(date +%s%3N)"
  started="${COMPONENT_STARTED_MS[$component]:-$finished}"
  printf 'component_timing component=%s status=%s duration_ms=%s\n' \
    "$component" "$status" "$((finished-started))" >>"$COMPONENT_TIMING_FILE"
}

require_relink_tree() {
  local root=$1 label=$2
  [[ -d "$root" && ! -L "$root" ]] || {
    echo "ERROR: $label relink tree is missing or unsafe: $root" >&2
    exit 1
  }
  [[ -z "$(find "$root" -type l -print -quit)" ]] || {
    echo "ERROR: $label relink tree contains a symlink: $root" >&2
    exit 1
  }
  [[ -n "$(find "$root" -type f \( -name '*.o' -o -name '*.a' \) -print -quit)" ]] || {
    echo "ERROR: $label relink tree contains no object/archive files: $root" >&2
    exit 1
  }
}

verify_pinned_input() {
  local relative=$1 manifest="$INPUTS/SHA256SUMS" expected actual
  [[ "$relative" != /* && "$relative" != *..* && -f "$INPUTS/$relative" &&
     ! -L "$INPUTS/$relative" && -f "$manifest" && ! -L "$manifest" ]] || {
    echo "ERROR: unsafe or missing pinned input: $relative" >&2; return 1
  }
  expected="$(python3 - "$manifest" "$relative" <<'PY'
import pathlib, sys
manifest, wanted = pathlib.Path(sys.argv[1]), sys.argv[2]
matches = []
for line in manifest.read_text().splitlines():
    if "  " not in line:
        continue
    digest, name = line.split("  ", 1)
    if name == wanted:
        matches.append(digest)
if len(matches) != 1:
    raise SystemExit(1)
print(matches[0])
PY
)" || { echo "ERROR: input has no unique SHA256SUMS record: $relative" >&2; return 1; }
  actual="$(sha256sum "$INPUTS/$relative" | awk '{print $1}')"
  [[ "$actual" == "$expected" ]] || {
    echo "ERROR: pinned input hash mismatch: $relative" >&2; return 1
  }
}

adopt_feature_payload() {
  local feature=$1 source_payload=$2 source_manifest=$3 output_payload=$4 output_manifest=$5
  [[ -n "$source_payload" && -n "$source_manifest" ]] || {
    echo "ERROR: parity override for $feature requires payload and manifest" >&2; exit 1
  }
  [[ -f "$source_payload" && ! -L "$source_payload" &&
     -f "$source_manifest" && ! -L "$source_manifest" ]] || {
    echo "ERROR: parity override for $feature is not a regular payload/manifest pair" >&2; exit 1
  }
  cp -- "$source_payload" "$output_payload"
  cp -- "$source_manifest" "$output_manifest"
}

usage() {
  cat <<'EOF'
Usage: ./build.sh [--target radar_puffin|biscuit|lidar] [--targets radar_puffin,biscuit] \
  [--defconfig] [--profile development|ota] \
  [--service-profile diagnostic|production] \
  [--feature-policy exclude|preserve|redistributable|community-noncommercial] \
  [--update-channel dev|stable] \
  [--reuse-components] \
  [--no-publish]

Builds the current LibreEcho-Kernel image (ARM32 zImage or ARM64 Image)
incrementally, packages the target envelope, runs the independent image
verifier, and publishes pipeline/out/CURRENT for Radar Puffin.

--no-publish writes the immutable run and its CURRENT.candidate record but
leaves canonical pipeline/out/CURRENT and pipeline/out/current untouched.

No image is overwritten. Every run gets its own immutable directory.
EOF
}

TARGET="${LIBREECHO_TARGET:-radar_puffin}"
TARGETS="${LIBREECHO_TARGETS:-}"
defconfig=0
publish_current=1
while (($#)); do
  case "$1" in
    --target) shift; TARGET="${1:?--target requires a value}"; TARGETS="$TARGET" ;;
    --targets) shift; TARGETS="${1:?--targets requires a comma-separated list}" ;;
    --defconfig) defconfig=1 ;;
    --no-publish) publish_current=0 ;;
    --profile)
      shift
      (($#)) || { echo "ERROR: --profile requires a value" >&2; exit 1; }
      IMAGE_PROFILE=$1
      ;;
    --service-profile)
      shift
      (($#)) || { echo "ERROR: --service-profile requires a value" >&2; exit 1; }
      SERVICE_PROFILE=$1
      SERVICE_PROFILE_EXPLICIT=1
      ;;
    --feature-policy)
      shift
      (($#)) || { echo "ERROR: --feature-policy requires a value" >&2; exit 1; }
      FEATURE_POLICY=$1
      ;;
    --update-channel)
      shift
      (($#)) || { echo "ERROR: --update-channel requires a value" >&2; exit 1; }
      UPDATE_CHANNEL=$1
      ;;
    --reuse-components)
      REUSE_COMPONENT_CACHE=1
      ;;
    -h|--help) usage; exit 0 ;;
    *) echo "ERROR: unknown option: $1" >&2; usage >&2; exit 1 ;;
  esac
  shift
done
if [[ "$SERVICE_PROFILE_EXPLICIT" != 1 ]]; then
  if [[ "$IMAGE_PROFILE" == ota ]]; then
    SERVICE_PROFILE=production
  else
    SERVICE_PROFILE=diagnostic
  fi
fi
# Resolve the registry before cache restore/compilation. Scaffolding requires
# identical kernel/DTB/feature inputs across the selected target set.
TARGETS="${TARGETS:-$TARGET}"
python3 -B "$PIPELINE/ci/validate-targets.py" --targets "$TARGETS"
IFS=, read -r -a selected_targets <<< "$TARGETS"
TARGET="${selected_targets[0]}"
# Child builders, the UI bundle among them, read the target from the
# environment, so a target chosen with --target has to reach them too.
export LIBREECHO_TARGET="$TARGET"
target_values="$(python3 -B "$PIPELINE/ci/validate-targets.py" --targets "$TARGET" --shell)"
eval "$target_values" # only schema-validated identifiers/digests; no user strings
case "$KERNEL_ARCH" in
  arm)
    KERNEL_IMAGE_NAME=zImage
    KERNEL_BOOT_SUBDIR=arch/arm/boot
    KERNEL_DTS_SUBDIR=arch/arm/boot/dts
    KERNEL_DTB_TARGET=$KERNEL_DTB_NAME
    KERNEL_CROSS="${LIBREECHO_KERNEL_CROSS:-$CROSS}"
    ;;
  arm64)
    KERNEL_IMAGE_NAME=Image
    KERNEL_BOOT_SUBDIR=arch/arm64/boot
    KERNEL_DTS_SUBDIR=arch/arm64/boot/dts
    KERNEL_DTB_TARGET=$KERNEL_DTB_NAME
    # The host cross is pinned separately from the armv7 userspace cross; no
    # userspace binary is ever built with it.
    KERNEL_CROSS="${LIBREECHO_AARCH64_CROSS:-}"
    [[ -n "$KERNEL_CROSS" ]] || {
      echo "ERROR: target $TARGET needs the pinned aarch64 kernel cross; set LIBREECHO_AARCH64_CROSS to the staged usr/bin/aarch64-linux-gnu- prefix" >&2
      exit 1
    }
    ;;
  *) echo "ERROR: unsupported descriptor kernel arch: $KERNEL_ARCH" >&2; exit 1 ;;
esac
# KERNEL_DTB_NAME is the kernel make target relative to the kernel's DTS
# directory, arch/$KERNEL_ARCH/boot/dts (Linux 6.18:
# mediatek/libreecho-radar-puffin.dtb). Runs, image packaging and
# combined-release parity use the bare file name.
KERNEL_DTB_FILE="${KERNEL_DTB_NAME##*/}"
# Image tools are target-specific: the MT8167 envelope builder/verifier cannot
# package an MT8163 image and vice versa. Userspace components stay on the
# shared ARM32 tree, so Lidar names it separately in its descriptor.
TOOLS_DIR="$TOOLING_SRC/tools/$USERSPACE_TOOLS_PROFILE"
IMAGE_TOOLS_DIR="$TOOLING_SRC/tools/$TOOLS_PROFILE"
LIDAR_TOOLS_DIR="$TOOLING_SRC/tools/mt8167-arm64"
# Lidar needs a supplicant built with CONFIG_BGSCAN_SIMPLE=y; radar and biscuit
# keep the shared config and its cache key untouched.
LIDAR_WPA_CONFIG="$LIDAR_TOOLS_DIR/wpa-supplicant/wpa_supplicant-2.10.config"
WPA_BUILD_CONFIG_ARGS=()
WPA_VARIANT_KEY_ARGS=()
if [[ "$TARGET" == lidar ]]; then
  WPA_BUILD_CONFIG_ARGS=(--config "$LIDAR_WPA_CONFIG")
  WPA_VARIANT_KEY_ARGS=(--value "target=lidar" --file "variant-config=$LIDAR_WPA_CONFIG")
  WPA_OUTPUT="$GENERATED_ROOT/wpa_supplicant-2.10-lidar"
  WPA_SUPPLICANT="$WPA_OUTPUT/wpa_supplicant"
fi
NETWORK_TOOLS_BUILDER="$TOOLS_DIR/network-tools/build_wireless_tools.sh"
OTA_DIR="$TOOLS_DIR/ota"
OTA_PUBLIC_KEY="$OTA_DIR/ota-public-key.hex"
# A lab key override is accepted for Lidar only; radar and biscuit always use
# the Platform release key.
if [[ "$TARGET" == lidar ]]; then
  OTA_PUBLIC_KEY="${LIBREECHO_OTA_PUBLIC_KEY:-$OTA_DIR/ota-public-key.hex}"
fi
PLATFORM_RUNTIME_VERIFIER="$TOOLS_DIR/feature_runtime/verify_runtime.py"
MBEDTLS_BUILDER="$TOOLS_DIR/mbedtls/build_mbedtls.sh"
MBEDTLS_SOURCE_LOCK="$TOOLS_DIR/mbedtls/SOURCE.lock"
ADBD_BUILDER="$TOOLS_DIR/adbd/build_adbd.sh"
BOOT_ENVELOPE_GENERATOR="$IMAGE_TOOLS_DIR/generate_boot_envelope.py"
# Lidar needs the public MT7668 firmware pair. No stock boot readback is read:
# the MT8167 builder generates its own MediaTek header and appends our DTB as
# the sole tree.
LIDAR_WIFI_PATCH="${LIBREECHO_LIDAR_WIFI_PATCH:-$INPUTS/mt7668pr2h.bin}"
LIDAR_WIFI_LICENCE="${LIBREECHO_LIDAR_WIFI_LICENCE:-$INPUTS/LICENCE.mediatek}"
LIDAR_EFR32_SOURCE="$LIDAR_TOOLS_DIR/efr32/lidar-efr32.c"
OTBR_BUILDER="$LIDAR_TOOLS_DIR/otbr/build_otbr.sh"
OTBR_SOURCE="${LIBREECHO_OTBR_SOURCE:-}"
OTBR_DEPS="${LIBREECHO_OTBR_DEPS:-}"
# The ARM32 v1 bridge is the default for both legacy targets. Lidar only ships
# signed v3 OTA images, because its boot chain has no v1 updater slot.
if [[ -z "$OTA_FORMAT" ]]; then
  if [[ "$KERNEL_ARCH" == arm64 ]]; then OTA_FORMAT=v3; else OTA_FORMAT=v1; fi
fi
if [[ -z "$OTA_SIGNING_MODE" ]]; then
  if [[ "$KERNEL_ARCH" == arm64 ]]; then OTA_SIGNING_MODE=local; else OTA_SIGNING_MODE=github; fi
fi
platform_args() {
  local output
  output="$(python3 -B "$PIPELINE/ci/platform-target-args.py" --tool "$1" --target "$TARGET" "${@:2}")" || return
  TARGET_TOOL_ARGS=()
  [[ -z "$output" ]] || mapfile -t TARGET_TOOL_ARGS <<< "$output"
}
# Probe the whole target/tool frontier now, not after an expensive build.
for probe_target in "${selected_targets[@]}"; do
  for probe_tool in build_recovery_image.py verify_recovery_image.py; do
    python3 -B "$PIPELINE/ci/platform-target-args.py" --tool "$IMAGE_TOOLS_DIR/$probe_tool" --target "$probe_target" >/dev/null
  done
  if [[ "$KERNEL_ARCH" == arm ]]; then
    for probe_tool in generate_boot_envelope.py; do
      python3 -B "$PIPELINE/ci/platform-target-args.py" --tool "$IMAGE_TOOLS_DIR/$probe_tool" --target "$probe_target" >/dev/null
    done
    python3 -B "$PIPELINE/ci/platform-target-args.py" --tool "$TOOLS_DIR/ota/make_ota_bundle.py" --target "$probe_target" >/dev/null
  fi
done
case "$IMAGE_PROFILE" in development|ota) ;; *) echo "ERROR: invalid image profile: $IMAGE_PROFILE" >&2; exit 1 ;; esac
case "$SERVICE_PROFILE" in diagnostic|production) ;; *) echo "ERROR: invalid service profile: $SERVICE_PROFILE" >&2; exit 1 ;; esac
case "$UPDATE_CHANNEL" in dev|stable) ;; *) echo "ERROR: invalid update channel: $UPDATE_CHANNEL" >&2; exit 1 ;; esac
if [[ "$UPDATE_CHANNEL" == dev ]]; then
  ADBD_TCP_PORT=5555
else
  ADBD_TCP_PORT=0
fi
FEATURES_ENABLED=0
WAKEWORD_ENABLED=0
policy_token=
release_scope=
case "$FEATURE_POLICY" in
  exclude) policy_token=exclude ;;
  preserve) FEATURES_ENABLED=1; WAKEWORD_ENABLED=1; policy_token=preserve ;;
  redistributable) policy_token=redistrib; FEATURES_ENABLED=1; WAKEWORD_ENABLED=0; release_scope=commercially-unrestricted ;;
  community-noncommercial) policy_token=community-nc; FEATURES_ENABLED=1; WAKEWORD_ENABLED=1; release_scope=community-noncommercial ;;
  *) echo "ERROR: invalid feature policy: $FEATURE_POLICY" >&2; exit 1 ;;
esac
case "$PUBLIC_RELEASE_MODE" in 0|1) ;; *) echo "ERROR: LIBREECHO_PUBLIC_RELEASE must be 0 or 1" >&2; exit 1 ;; esac
case "$SOURCE_OFFERS_MODE" in
  '') SOURCE_OFFERS_MODE=1 ;;
  0|1) ;;
  *) echo "ERROR: LIBREECHO_SOURCE_OFFERS must be 0 or 1" >&2; exit 1 ;;
esac
if [[ "$PUBLIC_RELEASE_MODE" == 1 ]]; then
  SOURCE_OFFERS_MODE=0
fi
if [[ "$FEATURE_POLICY" == exclude && "$SERVICE_PROFILE" != diagnostic ]]; then
  echo "ERROR: feature exclusion requires --service-profile diagnostic" >&2
  exit 1
fi
if [[ "$PUBLIC_RELEASE_MODE" == 1 ]]; then
  [[ $publish_current -eq 0 ]] || {
    echo "ERROR: public-release mode requires --no-publish" >&2; exit 1
  }
  [[ -n "$PRODUCT_SRC" ]] || {
    echo "ERROR: set LIBREECHO_PRODUCT_SRC to an explicit product Git worktree" >&2; exit 1
  }
  [[ -n "$release_scope" ]] || {
    echo "ERROR: public-release mode requires redistributable or community-noncommercial policy" >&2
    exit 1
  }
  git -C "$PRODUCT_SRC" rev-parse --show-toplevel >/dev/null 2>&1 || {
    echo "ERROR: product source is not a Git worktree: $PRODUCT_SRC" >&2; exit 1
  }
  [[ -z "$(git -C "$PRODUCT_SRC" status --porcelain=v1)" ]] || {
    echo "ERROR: public product source worktree is dirty" >&2; exit 1
  }
  [[ -x "$PRODUCT_SRC/tools/check-release-components.py" ]] || {
    echo "ERROR: public product component gate is unavailable" >&2; exit 1
  }
  python3 -B "$PRODUCT_SRC/tools/check-release-components.py" \
    --components "$PRODUCT_SRC/release/components.json" \
    --release-scope "$release_scope"
  product_head="$(git -C "$PRODUCT_SRC" rev-parse HEAD)"
  product_state=clean
  product_diffsha="$(source_state_sha256 "$PRODUCT_SRC")"
fi
if [[ "$KERNEL_ARCH" == arm ]]; then
# The audio FPGA and its SPI driver are MT8163 hardware. A kernel family that
# does not use them declares what it needs in its target descriptor.
if [[ "$FEATURES_ENABLED" == 1 && "$SERVICE_PROFILE" == production ]]; then
  fpga_firmware="$KERNEL_SRC/firmware/i2s_to_spi_v34.bin"
  [[ -f "$fpga_firmware" && ! -L "$fpga_firmware" ]] || {
    echo "ERROR: full-feature production build requires the MT8163 audio FPGA firmware" >&2; exit 1
  }
  [[ "$(sha256sum "$fpga_firmware" | awk '{print $1}')" == \
     77a558bacdaaf9e343f02f2d74f27a5f2bb2dc8b6d66cc2499b60ed14ef62fe6 ]] || {
    echo "ERROR: MT8163 audio FPGA firmware identity mismatch" >&2; exit 1
  }
  grep -qx 'CONFIG_SND_SOC_AMZN_MT8163_SPI_AUDIO=y' \
    "$KERNEL_SRC/arch/$KERNEL_ARCH/configs/$KERNEL_DEFCONFIG" || {
    echo "ERROR: full-feature production build requires the verified MT8163 audio driver" >&2; exit 1
  }
fi
fi
case "$OTA_SIGNING_MODE" in github|local) ;; *) echo "ERROR: invalid OTA signing mode: $OTA_SIGNING_MODE" >&2; exit 1 ;; esac
case "$OTA_FORMAT" in
  v1) ;;
  v3)
    [[ "$OTA_RELEASE" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || { echo "ERROR: v3 requires version X.Y.Z" >&2; exit 1; }
    [[ "$OTA_TARGET_RELEASE_TAG" =~ ^(radar-puffin|libreecho)-(v[0-9]+\.[0-9]+\.[0-9]+|(build|nightly)-[a-f0-9]{7}-[a-f0-9]{16}-[a-f0-9]{16})$ ]] || { echo "ERROR: v3 requires immutable LIBREECHO_TARGET_RELEASE_TAG" >&2; exit 1; }
    [[ "$OTA_EXPECTED_PUBLIC_KEY_SHA256" =~ ^[0-9a-f]{64}$ && -f "$OTA_PUBLIC_KEY" && ! -L "$OTA_PUBLIC_KEY" ]] || { echo "ERROR: v3 requires trusted image key anchor" >&2; exit 1; }
    [[ "$(sha256sum "$OTA_PUBLIC_KEY" | awk '{print $1}')" == "$OTA_EXPECTED_PUBLIC_KEY_SHA256" ]] || { echo "ERROR: v3 image key anchor mismatch" >&2; exit 1; }
    [[ "$IMAGE_PROFILE" == ota ]] || { echo "ERROR: v3 requires OTA image profile" >&2; exit 1; }
    ;;
  *) echo "ERROR: invalid OTA format: $OTA_FORMAT (expected v1 or v3)" >&2; exit 1 ;;
esac

[[ -x "${CROSS}gcc" ]] || { echo "ERROR: ARM32 compiler not found: ${CROSS}gcc" >&2; exit 1; }
[[ -x "$AUDIO_CC" ]] || { echo "ERROR: ARM32 audio probe compiler not found: $AUDIO_CC" >&2; exit 1; }
git -C "$KERNEL_SRC" rev-parse --show-toplevel >/dev/null 2>&1 || {
  echo "ERROR: kernel source is not a Git worktree: $KERNEL_SRC" >&2; exit 1;
}
git -C "$TOOLING_SRC" rev-parse --show-toplevel >/dev/null 2>&1 || {
  echo "ERROR: tooling source is not a Git worktree: $TOOLING_SRC" >&2; exit 1;
}
[[ -d "$TOOLS_DIR" ]] || {
  echo "ERROR: target tooling directory not found: $TOOLS_DIR" >&2; exit 1;
}
[[ -d "$UI_SOURCE" ]] || { echo "ERROR: missing LibreEcho-UI source: $UI_SOURCE" >&2; exit 1; }
if [[ "$FEATURES_ENABLED" == 1 ]]; then
  for tts_input in "$TTS_NORTHERN_MALE_MODEL" "$TTS_FEMALE_MODEL" "$TTS_TOKENS"; do
    [[ -f "$tts_input" && ! -L "$tts_input" ]] || {
      echo "ERROR: missing reviewed TTS input: $tts_input" >&2
      exit 1
    }
  done
  [[ -d "$TTS_ESPEAK_DATA" && ! -L "$TTS_ESPEAK_DATA" ]] || {
    echo "ERROR: missing reviewed eSpeak runtime data: $TTS_ESPEAK_DATA" >&2
    exit 1
  }
  if [[ "$WAKEWORD_ENABLED" == 1 ]]; then
    for wake_input in "$WAKE_SPEEX_ARCHIVE" "$WAKE_MEL_MODEL" \
        "$WAKE_EMBEDDING_MODEL" "$WAKE_CLASSIFIER_MODEL" \
        "$WAKE_PTE_DIR/melspectrogram.pte" "$WAKE_PTE_DIR/embedding.pte"; do
      [[ -f "$wake_input" && ! -L "$wake_input" ]] || {
        echo "ERROR: missing reviewed wakeword input: $wake_input" >&2
        exit 1
      }
    done
    [[ -f "$WAKE_ET_SOURCE/version.txt" && ! -L "$WAKE_ET_SOURCE" ]] || {
      echo "ERROR: missing pinned ExecuTorch source: $WAKE_ET_SOURCE" >&2
      exit 1
    }
    for wake_tflm_dir in "$WAKE_TFLM_SOURCE" "$WAKE_TFLM_FLATBUFFERS_SOURCE" \
        "$WAKE_TFLM_KISSFFT_SOURCE" "$WAKE_TFLM_PRINTF_SOURCE" \
        "$WAKE_TFLM_MODELS_ROOT"; do
      [[ -d "$wake_tflm_dir" && ! -L "$wake_tflm_dir" ]] || {
        echo "ERROR: missing pinned microWakeWord input directory: $wake_tflm_dir" >&2
        exit 1
      }
    done
    [[ -d "$WAKE_TFLM_SOURCE/.git" ]] || {
      echo "ERROR: missing pinned TensorFlow Lite Micro source: $WAKE_TFLM_SOURCE" >&2
      exit 1
    }
    python3 "$PIPELINE/ci/fetch-public-deps.py" \
      "$PIPELINE/inputs/public-inputs.json" \
      --verify-wake-models "$WAKE_TFLM_MODELS_ROOT"
    for wake_model in alexa okay_nabu hey_jarvis hey_mycroft vad; do
      for wake_model_file in \
          "$WAKE_TFLM_MODELS_ROOT/$wake_model.tflite" \
          "$WAKE_TFLM_MODELS_ROOT/$wake_model.json"; do
        [[ -f "$wake_model_file" && ! -L "$wake_model_file" ]] || {
          echo "ERROR: missing microWakeWord model input: $wake_model_file" >&2
          exit 1
        }
      done
    done
  fi
  for stt_input in "$STT_ENCODER" "$STT_DECODER" "$STT_JOINER" \
      "$STT_TOKENS" "$STT_MODEL_LICENSE"; do
    [[ -f "$stt_input" && ! -L "$stt_input" ]] || {
      echo "ERROR: missing reviewed English STT input: $stt_input" >&2
      exit 1
    }
  done
  for assistant_input in "$ASSISTANT_CURL_SOURCE" "$ASSISTANT_CA_BUNDLE" \
      "$ASSISTANT_CA_COPYRIGHT"; do
    [[ -f "$assistant_input" && ! -L "$assistant_input" ]] || {
      echo "ERROR: missing reviewed assistant runtime input: $assistant_input" >&2
      exit 1
    }
  done
  [[ -f "$AIRPLAY_ALSA_DATA/alsa.conf" ]] || {
    echo "ERROR: missing host ALSA runtime data: $AIRPLAY_ALSA_DATA" >&2
    echo "       Install the architecture-independent libasound2-data package or set LIBREECHO_AIRPLAY_ALSA_DATA." >&2
    exit 1
  }
  [[ -x "$AIRPLAY_PLISTUTIL" && ! -L "$AIRPLAY_PLISTUTIL" ]] || {
    echo "ERROR: missing regular pinned host plistutil: $AIRPLAY_PLISTUTIL" >&2
    exit 1
  }
  [[ -d "$AIRPLAY_HOST_LIB" && ! -L "$AIRPLAY_HOST_LIB" &&
     -f "$AIRPLAY_HOST_LIB/libplist-2.0.so.4" &&
     ! -L "$AIRPLAY_HOST_LIB/libplist-2.0.so.4" ]] || {
    echo "ERROR: missing regular pinned host plistutil runtime: $AIRPLAY_HOST_LIB/libplist-2.0.so.4" >&2
    exit 1
  }
  [[ "$(find "$AIRPLAY_HOST_BIN" -mindepth 1 -maxdepth 1 -printf '%f\n' | LC_ALL=C sort)" == plistutil ]] || {
    echo "ERROR: pinned host plistutil directory contains unexpected entries" >&2
    exit 1
  }
  [[ "$(find "$AIRPLAY_HOST_LIB" -mindepth 1 -maxdepth 1 -printf '%f\n' | LC_ALL=C sort)" == libplist-2.0.so.4 ]] || {
    echo "ERROR: pinned host plistutil runtime directory contains unexpected entries" >&2
    exit 1
  }
  [[ -f "$AIRPLAY_TINYALSA_ARCHIVE" ]] || {
    echo "ERROR: missing pinned TinyALSA source archive: $AIRPLAY_TINYALSA_ARCHIVE" >&2
    exit 1
  }
fi
[[ -x "${UI_CROSS}gcc" ]] || {
  echo "ERROR: LibreEcho-UI ARM32 compiler not found: ${UI_CROSS}gcc" >&2; exit 1;
}
git -C "$UI_SOURCE" rev-parse --show-toplevel >/dev/null 2>&1 || {
  echo "ERROR: LibreEcho-UI source is not a Git worktree: $UI_SOURCE" >&2; exit 1;
}
if [[ "$KERNEL_ARCH" == arm ]]; then
  [[ -f "$BOOT_ENVELOPE_GENERATOR" ]] || { echo "ERROR: boot-envelope generator is missing" >&2; exit 1; }
fi
# The MT8167 Lidar builder builds its own MediaTek envelope from generated
# header constants; there is no separate envelope generator and no stock boot
# readback for it.
if [[ "$KERNEL_ARCH" == arm64 ]]; then
  # The MT7668 firmware pair is public and pinned; the override paths only
  # let a lab stage byte-identical copies, never different bytes.
  [[ "$LIDAR_WIFI_PATCH" == "$INPUTS/mt7668pr2h.bin" ]] || {
    echo "ERROR: the Lidar Wi-Fi patch must be the pinned public input $INPUTS/mt7668pr2h.bin" >&2
    exit 1
  }
  [[ "$LIDAR_WIFI_LICENCE" == "$INPUTS/LICENCE.mediatek" ]] || {
    echo "ERROR: the MediaTek firmware licence must be the pinned public input $INPUTS/LICENCE.mediatek" >&2
    exit 1
  }
  [[ -f "$LIDAR_WIFI_PATCH" && ! -L "$LIDAR_WIFI_PATCH" ]] || {
    echo "ERROR: missing or unsafe MT7668 Wi-Fi patch: $LIDAR_WIFI_PATCH" >&2
    exit 1
  }
  [[ -f "$LIDAR_WIFI_LICENCE" && ! -L "$LIDAR_WIFI_LICENCE" ]] || {
    echo "ERROR: missing or unsafe MediaTek firmware licence: $LIDAR_WIFI_LICENCE" >&2
    exit 1
  }
  [[ -f "$LIDAR_EFR32_SOURCE" && ! -L "$LIDAR_EFR32_SOURCE" ]] || {
    echo "ERROR: missing EFR32 radio source: $LIDAR_EFR32_SOURCE" >&2
    exit 1
  }
  # Thread is opt-in: the hub runs Off and Zigbee with lidar-efr32 alone, and
  # otbr-agent is built only when both OpenThread inputs are supplied.
  if [[ "$IMAGE_PROFILE" == ota && ( -n "$OTBR_SOURCE" || -n "$OTBR_DEPS" ) ]]; then
    [[ -x "$OTBR_BUILDER" ]] || {
      echo "ERROR: OpenThread border router builder is missing: $OTBR_BUILDER" >&2
      exit 1
    }
    [[ -n "$OTBR_SOURCE" && -d "$OTBR_SOURCE" && ! -L "$OTBR_SOURCE" ]] || {
      echo "ERROR: set LIBREECHO_OTBR_SOURCE to the pinned ot-br-posix checkout" >&2
      exit 1
    }
    [[ -n "$OTBR_DEPS" && -d "$OTBR_DEPS" && ! -L "$OTBR_DEPS" ]] || {
      echo "ERROR: set LIBREECHO_OTBR_DEPS to the build_otbr_deps.sh prefix" >&2
      exit 1
    }
  fi
fi
[[ -f "$OTA_PUBLIC_KEY" && ! -L "$OTA_PUBLIC_KEY" ]] || { echo "ERROR: missing OTA public key" >&2; exit 1; }
if [[ "$IMAGE_PROFILE" == ota && "$OTA_SIGNING_MODE" == local ]]; then
  [[ -f "$OTA_SIGNING_KEY" && ! -L "$OTA_SIGNING_KEY" ]] || {
    echo "ERROR: OTA profile requires a local signing key: $OTA_SIGNING_KEY" >&2
    exit 1
  }
  signing_mode="$(stat -c %a "$OTA_SIGNING_KEY")"
  (( (8#$signing_mode & 8#077) == 0 )) || {
    echo "ERROR: OTA signing key must not be group/world accessible" >&2
    exit 1
  }
fi
[[ -x "$OTA_MUSL_CC" && -f "$OTA_MUSL_SYSROOT/usr/include/errno.h" ]] || {
  echo "ERROR: missing ARMv7 musl compiler/sysroot for OTA boot control" >&2
  exit 1
}
for source_archive in "$BUSYBOX_SOURCE_ARCHIVE" "$MUSL_SOURCE_ARCHIVE" "$WPA_SOURCE_ARCHIVE" "$WIRELESS_TOOLS_SOURCE_ARCHIVE" "$WIRELESS_REGDB_SOURCE_ARCHIVE" "$LIBSODIUM_SOURCE_ARCHIVE"; do
  [[ -f "$source_archive" && ! -L "$source_archive" ]] || {
    echo "ERROR: missing public source archive: $source_archive" >&2
    exit 1
  }
done
[[ -x "${MUSL_CROSS_PREFIX}gcc" ]] || {
  echo "ERROR: musl ARMv7 cross compiler is unavailable: ${MUSL_CROSS_PREFIX}gcc" >&2
  exit 1
}
case "$SSH_ENABLED" in
  0|1) ;;
  *) echo "ERROR: LIBREECHO_SSH_ENABLED must be 0 or 1" >&2; exit 1 ;;
esac
[[ -x "$TOOLS_DIR/busybox/build_busybox.sh" && -x "$TOOLS_DIR/musl/build_musl.sh" && \
   -x "$TOOLS_DIR/wpa-supplicant/build_wpa_supplicant.sh" && \
   -x "$TOOLS_DIR/audio-tools/build_audio_tools.sh" ]] || {
  echo "ERROR: public core source builders are unavailable" >&2; exit 1;
}
if [[ "$PUBLIC_RELEASE_MODE" != 1 ]]; then
[[ -f "$WIFI_CONFIG" && ! -L "$WIFI_CONFIG" ]] || {
  echo "ERROR: missing build-local Wi-Fi profile: $WIFI_CONFIG" >&2
  echo "       Copy initramfs/wpa_supplicant.conf.example and configure it privately." >&2
  exit 1
}
fi
IMAGE_WIFI_CONFIG="$WIFI_CONFIG"
if [[ "$PUBLIC_RELEASE_MODE" == 1 ]]; then
  IMAGE_WIFI_CONFIG="$GENERATED_ROOT/public-wpa_supplicant.conf"
  "$PIPELINE/prepare-public-wifi-config.sh" "$IMAGE_WIFI_CONFIG"
fi
pinned_inputs=(tinyalsa-e43025bbf702eb7dd8edd48c1eb50530c60f1de8.tar.gz)
if [[ "$FEATURES_ENABLED" == 1 ]]; then
  SHERPA_SOURCE="${LIBREECHO_SHERPA_SOURCE:?ERROR: set LIBREECHO_SHERPA_SOURCE explicitly}"
  SHERPA_PREFIX="${LIBREECHO_SHERPA_PREFIX:?ERROR: set LIBREECHO_SHERPA_PREFIX explicitly}"
  ORT_BUILD="${LIBREECHO_ORT_BUILD:?ERROR: set LIBREECHO_ORT_BUILD explicitly}"
  ORT_PREFIX="${LIBREECHO_ORT_PREFIX:?ERROR: set LIBREECHO_ORT_PREFIX explicitly}"
  ESPEAK_SOURCE="${LIBREECHO_ESPEAK_SOURCE:?ERROR: set LIBREECHO_ESPEAK_SOURCE explicitly}"
  FLITE_SOURCE="${LIBREECHO_FLITE_SOURCE:?ERROR: set LIBREECHO_FLITE_SOURCE explicitly}"
  SPEEX_PREFIX="${LIBREECHO_SPEEX_PREFIX:?ERROR: set LIBREECHO_SPEEX_PREFIX explicitly}"
  if [[ "$SOURCE_OFFERS_MODE" == 1 ]]; then
    SOURCE_OFFER_INPUTS="${LIBREECHO_SOURCE_OFFER_INPUTS:?ERROR: set LIBREECHO_SOURCE_OFFER_INPUTS explicitly}"
  fi
  feature_directories=("$SHERPA_SOURCE" "$SHERPA_PREFIX" "$ORT_BUILD" "$ORT_PREFIX" "$ESPEAK_SOURCE" "$FLITE_SOURCE" "$SPEEX_PREFIX")
  [[ "$SOURCE_OFFERS_MODE" == 0 ]] || feature_directories+=("$SOURCE_OFFER_INPUTS")
  for directory in "${feature_directories[@]}"; do
    [[ -d "$directory" && ! -L "$directory" ]] || {
      echo "ERROR: explicit feature dependency is missing or a symlink: $directory" >&2
      exit 1
    }
  done
  if [[ "$PUBLIC_RELEASE_MODE" == 1 ]]; then
    # The public lane fetches Flite as source only; the neural dependency
    # builder compiles the static ARM32 archives into the neural cache
    # (flite-root/build). Stage them into the source tree at the exact
    # path the UI Makefile links from ($(FLITE_SRC)/build/arm-linux-gnueabihf/lib).
    FLITE_BUILT_ROOT="${LIBREECHO_FLITE_ROOT:?ERROR: set LIBREECHO_FLITE_ROOT explicitly}"
    [[ -d "$FLITE_BUILT_ROOT/build/arm-linux-gnueabihf/lib" && ! -L "$FLITE_BUILT_ROOT/build" ]] || {
      echo "ERROR: built Flite libraries are missing from the neural dependency cache: $FLITE_BUILT_ROOT" >&2
      exit 1
    }
    rm -rf "$FLITE_SOURCE/build"
    cp -a "$FLITE_BUILT_ROOT/build" "$FLITE_SOURCE/build"
  fi
  if [[ "$SOURCE_OFFERS_MODE" == 1 ]]; then
  [[ -x "$ASSEMBLE_SOURCE_OFFERS" ]] || {
    echo "ERROR: source-offer assembler is unavailable: $ASSEMBLE_SOURCE_OFFERS" >&2
    exit 1
  }
  fi
  pinned_inputs+=(
    curl-8.21.0.tar.xz ca-certificates-20260601.crt
    ca-certificates-20260601.copyright nqptp-1.2.9.tar.gz
    shairport-sync-5.6.2.tar.gz ffmpeg-6.1.6.tar.xz
    host-tools/bin/plistutil host-tools/lib/libplist-2.0.so.4
    host-tools/manifest.json host-tools/share/libplist/copyright
    host-tools/share/libplist/COPYING.LESSER
    host-tools/source/libplist_2.3.0.orig.tar.bz2
    host-tools/source/libplist_2.3.0-1~exp2build2.debian.tar.xz
    host-tools/source/libplist_2.3.0-1~exp2build2.dsc
  )
  if [[ "$WAKEWORD_ENABLED" == 1 ]]; then
    pinned_inputs+=(speexdsp-SpeexDSP-1.2.1.tar.gz melspectrogram.onnx embedding_model.onnx alexa_v0.1.onnx
      wakeword-executorch/melspectrogram.pte wakeword-executorch/embedding.pte)
  fi
fi
if [[ "$KERNEL_ARCH" == arm64 ]]; then
  pinned_inputs+=(mt7668pr2h.bin LICENCE.mediatek)
fi
for pinned_input in "${pinned_inputs[@]}"; do
  verify_pinned_input "$pinned_input"
done
if [[ "$FEATURES_ENABLED" == 1 ]]; then
  env LD_LIBRARY_PATH="$AIRPLAY_HOST_LIB${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}" \
    "$AIRPLAY_PLISTUTIL" --help >/dev/null 2>&1 || {
      echo "ERROR: pinned host plistutil runtime check failed" >&2
      exit 1
    }
fi

mkdir -p "$KERNEL_OUT" "$RUNS"
exec 9>"$PIPELINE/.build.lock"
flock -n 9 || { echo "ERROR: another build is already running" >&2; exit 1; }
: >"$COMPONENT_TIMING_FILE"
: >"$COMPONENT_IDENTITY_FILE"
declare -A COMPONENT_STARTED_MS=()

# Cache keys are content-addressed and component-specific.  The clean lane
# (default) still rebuilds every component, but stores the verified outputs so
# an explicit iteration build can reuse only unchanged components.
ota_musl_key_args=(
  --tree "ota-musl-gcc-libexec=$OTA_MUSL_GCC_LIBEXEC"
  --file "ota-musl-native-isl=$OTA_MUSL_NATIVE_ROOT/usr/lib/libisl.so.23"
  --file "ota-musl-native-mpc=$OTA_MUSL_NATIVE_ROOT/usr/lib/libmpc.so.3"
  --file "ota-musl-native-mpfr=$OTA_MUSL_NATIVE_ROOT/usr/lib/libmpfr.so.6"
  --file "ota-musl-native-gmp=$OTA_MUSL_NATIVE_ROOT/usr/lib/libgmp.so.10"
  --file "ota-musl-native-zlib=$OTA_MUSL_NATIVE_ROOT/usr/lib/libz.so.1"
  --file "ota-musl-native-zstd=$OTA_MUSL_NATIVE_ROOT/usr/lib/libzstd.so.1"
  --file "ota-musl-native-jansson=$OTA_MUSL_NATIVE_ROOT/usr/lib/libjansson.so.4"
  --tree "ota-musl-target-bin=$OTA_MUSL_NATIVE_ROOT/usr/armv7-alpine-linux-musleabihf/bin"
  --tree "ota-musl-target-include=$OTA_MUSL_NATIVE_ROOT/usr/armv7-alpine-linux-musleabihf/include"
  --tree "ota-musl-target-gcc-lib=$OTA_MUSL_TARGET_GCC_LIB"
  --tree "ota-musl-sysroot-include=$OTA_MUSL_SYSROOT/usr/include"
)
for link_input in \
    crt1.o Scrt1.o rcrt1.o crti.o crtn.o libc.a libpthread.a libdl.a \
    librt.a libm.a libresolv.a libutil.a libcrypt.a libxnet.a \
    libssp_nonshared.a libstdc++.a libsupc++.a libatomic.a \
    ld-musl-armhf.so.1 libc.so; do
  link_label=${link_input//[^A-Za-z0-9_.-]/_}
  ota_musl_key_args+=(
    --file "ota-musl-sysroot-$link_label=$OTA_MUSL_SYSROOT/usr/lib/$link_input"
  )
done
CORE_TOOLCHAIN_KEY="$(component_cache_key toolchain \
  --value "toolchain_target=armv7-musleabihf" \
  --value "ota_toolchain_contract=v1" \
  --file "musl-gcc=${MUSL_CROSS_PREFIX}gcc" \
  --file "musl-ar=${MUSL_CROSS_PREFIX}ar" \
  --file "musl-ranlib=${MUSL_CROSS_PREFIX}ranlib" \
  --file "musl-strip=${MUSL_CROSS_PREFIX}strip" \
  --file "ota-musl-gcc=$OTA_MUSL_CC" \
  --file "ota-musl-ar=$OTA_MUSL_NATIVE_ROOT/usr/bin/armv7-alpine-linux-musleabihf-ar" \
  --file "ota-musl-ranlib=$OTA_MUSL_NATIVE_ROOT/usr/bin/armv7-alpine-linux-musleabihf-ranlib" \
  --file "ota-musl-strip=$OTA_MUSL_NATIVE_ROOT/usr/bin/armv7-alpine-linux-musleabihf-strip" \
  "${ota_musl_key_args[@]}")"
printf 'identity=core-toolchain sha256=%s\n' "$CORE_TOOLCHAIN_KEY" >>"$COMPONENT_IDENTITY_FILE"
echo "component_cache_root=$COMPONENT_CACHE_ROOT"
echo "component_cache_reuse=$REUSE_COMPONENT_CACHE"

echo "=== rebuilding or restoring core runtime components ==="
for component_dir in "$BUSYBOX_OUTPUT" "$MUSL_OUTPUT" "$WPA_OUTPUT" \
    "$CONNECTIVITY_HELPERS" "$AUDIO_TOOLS_DIR" "$WIRELESS_TOOLS_OUTPUT" \
    "$WIRELESS_REGDB_OUTPUT" "$LIBSODIUM_OUTPUT"; do
  rm -rf "$component_dir"
done

musl_cache_key="$(component_cache_key musl \
  --tree "platform-musl=$TOOLS_DIR/musl" --value "toolchain=$CORE_TOOLCHAIN_KEY" \
  --file "source-archive=$MUSL_SOURCE_ARCHIVE" --file "builder=$TOOLS_DIR/musl/build_musl.sh")"
musl_status=rebuilt
if ! component_cache_restore musl "$musl_cache_key" "$MUSL_OUTPUT"; then
  "$TOOLS_DIR/musl/build_musl.sh" \
    --archive "$MUSL_SOURCE_ARCHIVE" --output "$MUSL_OUTPUT" \
    --cc "${MUSL_CROSS_PREFIX}gcc" | tee "$GENERATED_ROOT/musl-build.log"
  component_cache_store musl "$musl_cache_key" "$MUSL_OUTPUT"
else
  musl_status=hit
  printf 'component_cache_hit=musl\n' >"$GENERATED_ROOT/musl-build.log"
fi

busybox_cache_key="$(component_cache_key busybox \
  --tree "platform-busybox=$TOOLS_DIR/busybox" --value "toolchain=$CORE_TOOLCHAIN_KEY" \
  --file "source-archive=$BUSYBOX_SOURCE_ARCHIVE" --file "builder=$TOOLS_DIR/busybox/build_busybox.sh")"
busybox_status=rebuilt
if ! component_cache_restore busybox "$busybox_cache_key" "$BUSYBOX_OUTPUT"; then
  "$TOOLS_DIR/busybox/build_busybox.sh" \
    --archive "$BUSYBOX_SOURCE_ARCHIVE" --output "$BUSYBOX_OUTPUT" \
    --cross-prefix "$MUSL_CROSS_PREFIX" --sysroot "$OTA_MUSL_SYSROOT" \
    | tee "$GENERATED_ROOT/busybox-build.log"
  component_cache_store busybox "$busybox_cache_key" "$BUSYBOX_OUTPUT"
else
  busybox_status=hit
  printf 'component_cache_hit=busybox\n' >"$GENERATED_ROOT/busybox-build.log"
fi

wpa_cache_key="$(component_cache_key wpa-supplicant \
  --tree "platform-wpa=$TOOLS_DIR/wpa-supplicant" --value "toolchain=$CORE_TOOLCHAIN_KEY" \
  --tree "linux-uapi=$ADBD_KERNEL_HEADERS" --file "source-archive=$WPA_SOURCE_ARCHIVE" \
  --file "libnl-source-archive=$LIBNL_SOURCE_ARCHIVE" \
  --file "builder=$TOOLS_DIR/wpa-supplicant/build_wpa_supplicant.sh" \
  "${WPA_VARIANT_KEY_ARGS[@]}")"
wpa_status=rebuilt
if ! component_cache_restore wpa-supplicant "$wpa_cache_key" "$WPA_OUTPUT"; then
  "$TOOLS_DIR/wpa-supplicant/build_wpa_supplicant.sh" \
    --archive "$WPA_SOURCE_ARCHIVE" --libnl-archive "$LIBNL_SOURCE_ARCHIVE" \
    --output "$WPA_OUTPUT" \
    --cc "${MUSL_CROSS_PREFIX}gcc" --sysroot "$OTA_MUSL_SYSROOT" \
    --kernel-headers "$ADBD_KERNEL_HEADERS" "${WPA_BUILD_CONFIG_ARGS[@]}" \
    | tee "$GENERATED_ROOT/wpa-supplicant-build.log"
  component_cache_store wpa-supplicant "$wpa_cache_key" "$WPA_OUTPUT"
else
  wpa_status=hit
  printf 'component_cache_hit=wpa-supplicant\n' >"$GENERATED_ROOT/wpa-supplicant-build.log"
fi
if [[ "$PUBLIC_RELEASE_MODE" == 1 ]]; then
  wpa_catalog_sha="$(python3 - "$PRODUCT_SRC/release/components.json" "$TARGET" <<'PY'
import json, sys
components = json.load(open(sys.argv[1]))["components"]
item = next(item for item in components if item["id"] == "wpa-supplicant")
if sys.argv[2] == "lidar":
    print(item["target_variants"]["lidar"]["binary_sha256"])
else:
    print(item["binary_sha256"])
PY
)"
  if [[ "$TARGET" == lidar ]]; then
    wpa_config_catalog_sha="$(python3 - "$PRODUCT_SRC/release/components.json" <<'PY'
import json, sys
components = json.load(open(sys.argv[1]))["components"]
item = next(item for item in components if item["id"] == "wpa-supplicant")
print(item["target_variants"]["lidar"]["config_sha256"])
PY
)"
    wpa_config_built_sha="$(sha256sum "$LIDAR_WPA_CONFIG" | awk '{print $1}')"
    [[ "$wpa_config_built_sha" == "$wpa_config_catalog_sha" ]] || {
      echo "ERROR: wpa_supplicant config catalog identity mismatch: catalog=$wpa_config_catalog_sha built=$wpa_config_built_sha" >&2
      exit 1
    }
  fi
  wpa_built_sha="$(sha256sum "$WPA_OUTPUT/wpa_supplicant" | awk '{print $1}')"
  [[ "$wpa_built_sha" == "$wpa_catalog_sha" ]] || {
    echo "ERROR: wpa_supplicant catalog identity mismatch: catalog=$wpa_catalog_sha built=$wpa_built_sha" >&2
    exit 1
  }
fi

connectivity_cache_key="$(component_cache_key connectivity \
  --tree "platform-connectivity=$TOOLS_DIR/connectivity" \
  --tree "reviewed-connectivity=$PIPELINE/inputs/reviewed/connectivity" \
  --file "builder=$PIPELINE/ci/stage-reviewed-connectivity.py")"
connectivity_status=rebuilt
if ! component_cache_restore connectivity "$connectivity_cache_key" "$CONNECTIVITY_HELPERS"; then
  python3 -B "$PIPELINE/ci/stage-reviewed-connectivity.py" \
    --vendored "$PIPELINE/inputs/reviewed/connectivity" \
    --tools-dir "$TOOLS_DIR" \
    --output "$CONNECTIVITY_HELPERS" \
    | tee "$GENERATED_ROOT/connectivity-build.log"
  component_cache_store connectivity "$connectivity_cache_key" "$CONNECTIVITY_HELPERS"
else
  connectivity_status=hit
  printf 'component_cache_hit=connectivity\n' >"$GENERATED_ROOT/connectivity-build.log"
fi

audio_tools_cache_key="$(component_cache_key audio-tools \
  --tree "platform-audio-tools=$TOOLS_DIR/audio-tools" --value "toolchain=$CORE_TOOLCHAIN_KEY" \
  --tree "linux-uapi=$ADBD_KERNEL_HEADERS" --file "tinyalsa-archive=$AIRPLAY_TINYALSA_ARCHIVE" \
  --file "builder=$TOOLS_DIR/audio-tools/build_audio_tools.sh")"
audio_tools_status=rebuilt
if ! component_cache_restore audio-tools "$audio_tools_cache_key" "$AUDIO_TOOLS_DIR"; then
  "$TOOLS_DIR/audio-tools/build_audio_tools.sh" \
    --archive "$AIRPLAY_TINYALSA_ARCHIVE" --output "$AUDIO_TOOLS_DIR" \
    --cross-prefix "$MUSL_CROSS_PREFIX" --sysroot "$OTA_MUSL_SYSROOT" \
    --kernel-headers "$ADBD_KERNEL_HEADERS" \
    | tee "$GENERATED_ROOT/audio-tools-build.log"
  component_cache_store audio-tools "$audio_tools_cache_key" "$AUDIO_TOOLS_DIR"
else
  audio_tools_status=hit
  printf 'component_cache_hit=audio-tools\n' >"$GENERATED_ROOT/audio-tools-build.log"
fi
busybox_sha="$(sha256sum "$BUSYBOX_OUTPUT/busybox" | awk '{print $1}')"
musl_loader_sha="$(sha256sum "$MUSL_LOADER" | awk '{print $1}')"
wpa_supplicant_sha="$(sha256sum "$WPA_SUPPLICANT" | awk '{print $1}')"
echo "busybox_sha256=$busybox_sha"
echo "musl_loader_sha256=$musl_loader_sha"
echo "wpa_supplicant_sha256=$wpa_supplicant_sha"

if ((defconfig)) || [[ ! -f "$KERNEL_OUT/.config" ]]; then
  if ((defconfig)); then
    echo "=== regenerating $KERNEL_ARCH defconfig (requested) ==="
  else
    echo "=== generating $KERNEL_ARCH defconfig (new build directory) ==="
  fi
  make -C "$KERNEL_SRC" O="$KERNEL_OUT" ARCH="$KERNEL_ARCH" CROSS_COMPILE="$KERNEL_CROSS" \
    LD="${KERNEL_CROSS}ld.bfd" "$KERNEL_DEFCONFIG"
fi

recovery_marker_kconfig=0
if grep -Rqs --include='Kconfig*' 'config LIBREECHO_DEV_RECOVERY_MARKER' "$KERNEL_SRC"; then
  recovery_marker_kconfig=1
  case "$IMAGE_PROFILE" in
    development)
      grep -qxF 'CONFIG_LIBREECHO_DEV_RECOVERY_MARKER=y' "$KERNEL_OUT/.config" ||
        "$KERNEL_SRC/scripts/config" --file "$KERNEL_OUT/.config" -e LIBREECHO_DEV_RECOVERY_MARKER
      ;;
    ota)
      grep -qxF '# CONFIG_LIBREECHO_DEV_RECOVERY_MARKER is not set' "$KERNEL_OUT/.config" ||
        "$KERNEL_SRC/scripts/config" --file "$KERNEL_OUT/.config" -d LIBREECHO_DEV_RECOVERY_MARKER
      ;;
  esac
fi
make -s -C "$KERNEL_SRC" O="$KERNEL_OUT" ARCH="$KERNEL_ARCH" CROSS_COMPILE="$KERNEL_CROSS" \
  LD="${KERNEL_CROSS}ld.bfd" olddefconfig

# The 3.18 kernel carries the MediaTek controller and Android gadget under
# vendor symbols.  Linux 6.1 and 6.18 use the upstream MUSB controller and configfs
# gadget path.  Keep the contract explicit for both generations.
require_config() {
  local symbol="$1"
  local expected="$2"
  local line="CONFIG_${symbol}=${expected}"
  grep -qxF "$line" "$KERNEL_OUT/.config" || {
    echo "ERROR: required kernel config missing: $line" >&2
    exit 1
  }
}

require_any_config() {
  local expected="$1"
  shift
  local symbol
  for symbol in "$@"; do
    if grep -qxF "CONFIG_${symbol}=${expected}" "$KERNEL_OUT/.config"; then
      return 0
    fi
  done
  echo "ERROR: required kernel config missing one of: $* (expected ${expected})" >&2
  exit 1
}

require_any_config y USB_MTK_HDRC USB_MUSB_HDRC
if [[ "$KERNEL_ARCH" == arm ]] && grep -qxF 'CONFIG_USB_G_ANDROID=y' "$KERNEL_OUT/.config"; then
  :
elif grep -qxF 'CONFIG_USB_MUSB_HDRC=y' "$KERNEL_OUT/.config"; then
  # Generic FunctionFS is not enough: without the SoC glue and configfs
  # functions there is no UDC to bind and neither ADB nor networking can
  # enumerate.
  require_config CONFIGFS_FS y
  require_config USB_MUSB_MEDIATEK y
  require_config USB_CONFIGFS y
  require_config USB_CONFIGFS_F_FS y
  if [[ "$KERNEL_ARCH" == arm ]]; then
    require_config USB_CONFIGFS_RNDIS y
    require_config PINCTRL_MT8163 y
    require_config MTK_MT8163_CONSYS y
    require_config MTK_COMBO_WIFI y
    require_config LEDS_CLASS_MULTICOLOR y
    require_config LEDS_IS31FL32XX y
    require_config MTK_MT8163_BLUEZ_HCI y
    # Full-parity board closure: PMIC/reset/RTC/input/sensors/LEDs plus the
    # feature-payload and discovery primitives used by production services.
    require_config MFD_MT6397 y
    require_config REGULATOR_MT6323 y
    require_config POWER_RESET_MT6323 y
    require_config RTC_DRV_MT6397 y
    require_config KEYBOARD_MTK_PMIC y
    require_config PWM_MEDIATEK y
    require_config NVMEM_MTK_EFUSE y
    require_config IIO_ST_LSM6DSX y
    require_config AMZ_PRIVACY y
    require_config LEDS_MT6323 y
    require_config FILE_LOCKING y
    require_config INOTIFY_USER y
    require_config IP_MULTICAST y
    require_config BLK_DEV_LOOP y
    require_config SQUASHFS_LZ4 y
  fi
else
  require_config USB_CONFIGFS y
  require_config USB_CONFIGFS_F_FS y
fi
if [[ "$KERNEL_ARCH" == arm ]]; then
  require_config AEABI y
  if grep -qxF 'CONFIG_USB_MTK_HDRC=y' "$KERNEL_OUT/.config"; then
    require_config OABI_COMPAT y
  fi
fi
if (( recovery_marker_kconfig )); then
  if [[ "$IMAGE_PROFILE" == development ]]; then
    require_config LIBREECHO_DEV_RECOVERY_MARKER y
  elif ! grep -qxF '# CONFIG_LIBREECHO_DEV_RECOVERY_MARKER is not set' "$KERNEL_OUT/.config"; then
    echo "ERROR: OTA profile did not disable CONFIG_LIBREECHO_DEV_RECOVERY_MARKER" >&2
    exit 1
  fi
fi
if [[ "$KERNEL_ARCH" == arm ]]; then
# The Amazon MT8163 machine moved from the vendor 3.18 symbol to the
# 6.1/6.18 SPI/topology symbols.  Require both the machine and its transport.
require_any_config y MT_SND_SOC_8163_AMZN SND_SOC_MT8163_RADAR_PUFFIN
require_any_config y MT_SND_SOC_8163_AMZN SND_SOC_AMZN_MT8163_SPI_AUDIO
require_config SND_SOC_8_MICS y
if grep -qxF 'CONFIG_SND_SOC_MT8163_RADAR_PUFFIN=y' "$KERNEL_OUT/.config"; then
  require_config SND_SOC_TLV320AIC32X4 y
  require_config SND_SOC_TLV320AIC32X4_I2C y
  require_config SND_SOC_AMZN_MT8163_SPI_AUDIO y
  require_config SND_SOC_MT8163_RADAR_PUFFIN y
fi
if grep -q '^CONFIG_MT_SND_SOC_8163_AMZN_SPEAKER=y' "$KERNEL_OUT/.config"; then
  echo "ERROR: playback-only speaker closure conflicts with the full Amazon audio topology" >&2
  echo "       regenerate with: ./build.sh --defconfig" >&2
  exit 1
fi

# The Radar-Puffin 6.1/6.18 machine driver must clear the mute bit in the actual
# headphone-driver gain registers. Page-1 registers 18/19 are line-out
# gains; accepting those aliases would produce a bootable, enumerated ALSA
# card that remains acoustically silent.
radar_machine_source="$KERNEL_SRC/sound/soc/mediatek/mt8163/mt8163-radar-puffin.c"
radar_codec_header="$KERNEL_SRC/sound/soc/codecs/tlv320aic32x4.h"
radar_afe_source="$KERNEL_SRC/sound/soc/mediatek/mt8163/mt8163-afe.c"
require_source_marker() {
  local source=$1
  local marker=$2
  local label=$3
  grep -Fq -- "$marker" "$source" || {
    echo "ERROR: documented audio fix missing $label marker: $marker" >&2
    exit 1
  }
}
if [[ -f "$radar_machine_source" && -f "$radar_codec_header" &&
      -f "$radar_afe_source" ]]; then
  grep -Eq '#define[[:space:]]+RADAR_HPLGAIN[[:space:]]+RADAR_AIC32X4_REG\(1,[[:space:]]*16\)' \
    "$radar_machine_source" || {
      echo "ERROR: Radar-Puffin HPLGAIN must map to codec page 1 register 16" >&2
      exit 1
    }
  grep -Eq '#define[[:space:]]+RADAR_HPRGAIN[[:space:]]+RADAR_AIC32X4_REG\(1,[[:space:]]*17\)' \
    "$radar_machine_source" || {
      echo "ERROR: Radar-Puffin HPRGAIN must map to codec page 1 register 17" >&2
      exit 1
    }
  grep -Eq '#define[[:space:]]+AIC32X4_HPLGAIN[[:space:]]+AIC32X4_REG\(1,[[:space:]]*16\)' \
    "$radar_codec_header" || {
      echo "ERROR: TLV320AIC32x4 header does not confirm HPLGAIN register 16" >&2
      exit 1
    }
  grep -Eq '#define[[:space:]]+AIC32X4_HPRGAIN[[:space:]]+AIC32X4_REG\(1,[[:space:]]*17\)' \
    "$radar_codec_header" || {
      echo "ERROR: TLV320AIC32x4 header does not confirm HPRGAIN register 17" >&2
      exit 1
    }
  require_source_marker "$radar_machine_source" \
    'RADAR_PUFFIN_DAC_PROCESSING_BLOCK' 'PRB_P2 profile'
  require_source_marker "$radar_machine_source" \
    'radar_speaker_apply_profile(component, priv->speaker_profile)' \
    'speaker coefficients (selected per-target codec profile, Radar default)'
  require_source_marker "$radar_machine_source" \
    'RADAR_SPEAKER_PROFILE_RADAR = 0' 'Radar crossover as the default codec profile'
  radar_volume_contract="$KERNEL_SRC/sound/soc/mediatek/mt8163/test_radar_puffin_volume_preservation.py"
  [[ -f "$radar_volume_contract" && ! -L "$radar_volume_contract" ]] || {
    echo "ERROR: Radar-Puffin PCM volume preservation contract missing: $radar_volume_contract" >&2
    exit 1
  }
  python3 "$radar_volume_contract"
  # The accepted Linux 6.1/6.18 transport is duplicated stereo: the mono
  # programme is duplicated by userspace into L/R, and both physical HP
  # drivers must be unmuted.  The former MonoRight marker is obsolete and
  # would reject the production source that implements this policy.
  require_source_marker "$radar_machine_source" \
    'RADAR_HP_DRIVER_MUTE, 0' 'duplicated-stereo HP unmute'
  require_source_marker "$radar_afe_source" \
    'clk_set_parent(afe->aud_mux2, afe->apll2)' 'APLL2 parent selection'
  require_source_marker "$radar_afe_source" \
    'AFE_APLL2_DIV0_SEL_4' 'APLL2/4 divider programming'
  require_source_marker "$radar_afe_source" \
    'AFE_I2S_DIV1_ACTIVE_VALUE' 'AUDDIV1 programming'
  require_source_marker "$radar_afe_source" \
    'AFE_I05_TO_O03' 'DL1 left AFE route'
  require_source_marker "$radar_afe_source" \
    'AFE_I06_TO_O04' 'DL1 right AFE route'
fi
fi

# Kernel requirements that belong to one target come from its descriptor, so
# the build selects a contract by target instead of inferring it from the arch.
for requirement in "${KERNEL_REQUIRED_CONFIG[@]}"; do
  require_config "${requirement%%=*}" "${requirement#*=}"
done

if grep -qxF 'CONFIG_USB_G_ANDROID=y' "$KERNEL_OUT/.config" &&
   grep -q '^CONFIG_USB_FUNCTIONFS=' "$KERNEL_OUT/.config"; then
  echo "ERROR: CONFIG_USB_FUNCTIONFS conflicts with CONFIG_USB_G_ANDROID in this kernel" >&2
  exit 1
fi

echo "=== building $KERNEL_ARCH $KERNEL_IMAGE_NAME and $KERNEL_DTB_NAME (-j$JOBS) ==="
# Pin the kernel's build identity (user, host, timestamp, build number) so
# rebuilding the same commit with the same toolchain gives the same zImage.
# Without this the version banner records the CI runner's hostname and the
# wall clock, and a stable rebuild never matches the hardware-tested dev build.
kernel_build_epoch="$(git -C "$KERNEL_SRC" log -1 --format=%ct HEAD)"
KBUILD_BUILD_USER=libreecho KBUILD_BUILD_HOST=libreecho KBUILD_BUILD_VERSION=1 \
KBUILD_BUILD_TIMESTAMP="$(date -u -d "@$kernel_build_epoch" '+%a %b %e %H:%M:%S UTC %Y')" \
make -C "$KERNEL_SRC" O="$KERNEL_OUT" ARCH="$KERNEL_ARCH" CROSS_COMPILE="$KERNEL_CROSS" \
  LD="${KERNEL_CROSS}ld.bfd" -j"$JOBS" "$KERNEL_IMAGE_NAME" "$KERNEL_DTB_TARGET"

ZIMAGE_BUILD="$KERNEL_OUT/$KERNEL_BOOT_SUBDIR/$KERNEL_IMAGE_NAME"
SYSMAP_BUILD="$KERNEL_OUT/System.map"
KERNEL_DTB="$KERNEL_OUT/$KERNEL_DTS_SUBDIR/$KERNEL_DTB_NAME"
[[ -f "$ZIMAGE_BUILD" && -f "$SYSMAP_BUILD" && -f "$KERNEL_DTB" ]] || {
  echo "ERROR: kernel or DTB outputs missing" >&2; exit 1;
}
DTB_VERIFIER="$IMAGE_TOOLS_DIR/verify_${DTB_VERIFIER_ID}_dtb.py"
[[ -f "$DTB_VERIFIER" && ! -L "$DTB_VERIFIER" ]] || {
  echo "ERROR: target DTB verifier missing: $DTB_VERIFIER" >&2
  exit 1
}
python3 -B "$DTB_VERIFIER" --dtb "$KERNEL_DTB"

zsha="$(sha256sum "$ZIMAGE_BUILD" | awk '{print $1}')"
mapsha="$(sha256sum "$SYSMAP_BUILD" | awk '{print $1}')"
if [[ -n "$KERNEL_ZIMAGE_OVERRIDE" || -n "$KERNEL_SYSTEM_MAP_OVERRIDE" ]]; then
  [[ -n "$KERNEL_ZIMAGE_OVERRIDE" && -n "$KERNEL_ZIMAGE_OVERRIDE_SHA256" &&
     -n "$KERNEL_SYSTEM_MAP_OVERRIDE" && -n "$KERNEL_SYSTEM_MAP_OVERRIDE_SHA256" ]] || {
    echo "ERROR: kernel parity requires zImage/System.map paths and hashes together" >&2; exit 1
  }
  [[ "$(sha256sum "$KERNEL_ZIMAGE_OVERRIDE" | awk '{print $1}')" == "$KERNEL_ZIMAGE_OVERRIDE_SHA256" ]] || {
    echo "ERROR: kernel zImage parity override hash mismatch" >&2; exit 1
  }
  [[ "$(sha256sum "$KERNEL_SYSTEM_MAP_OVERRIDE" | awk '{print $1}')" == "$KERNEL_SYSTEM_MAP_OVERRIDE_SHA256" ]] || {
    echo "ERROR: kernel System.map parity override hash mismatch" >&2; exit 1
  }
  zsha="$KERNEL_ZIMAGE_OVERRIDE_SHA256"
  mapsha="$KERNEL_SYSTEM_MAP_OVERRIDE_SHA256"
fi
dtbsha="$(sha256sum "$KERNEL_DTB" | awk '{print $1}')"
head="$(git -C "$KERNEL_SRC" rev-parse --short=12 HEAD 2>/dev/null || echo nogit)"
ui_commit="$(git -C "$UI_SOURCE" rev-parse HEAD)"
ui_diff_sha="$(source_state_sha256 "$UI_SOURCE")"
dirty=clean
[[ -z "$(git -C "$KERNEL_SRC" status --porcelain)" ]] || dirty=dirty
kernel_diffsha="$(source_state_sha256 "$KERNEL_SRC")"
tooling_head="$(git -C "$TOOLING_SRC" rev-parse HEAD)"
tooling_state=clean
[[ -z "$(git -C "$TOOLING_SRC" status --porcelain)" ]] || tooling_state=dirty
tooling_diffsha="$(source_state_sha256 "$TOOLING_SRC")"
build_head="$(git -C "$PIPELINE" rev-parse HEAD)"
build_state=clean
[[ -z "$(git -C "$PIPELINE" status --porcelain)" ]] || build_state=dirty
build_diffsha="$(source_state_sha256 "$PIPELINE")"
run_id="$(date -u +%Y%m%dT%H%M%SZ)-${head}-${dirty}-${IMAGE_PROFILE}-${SERVICE_PROFILE}-${UPDATE_CHANNEL}-${policy_token}-ssh${SSH_ENABLED}-ui${ui_commit:0:8}-${zsha:0:8}"
[[ "$TARGET" == radar_puffin ]] || run_id="$run_id-$TARGET"
RUN="$RUNS/$run_id"
mkdir -p "$RUN/components"
COMPONENTS_MANIFEST="$RUN/components.json"
# Every cacheable output is copied into the immutable run before it is used by
# image aggregation or provenance.  Shared generated/cache paths never escape
# this materialization boundary.
component_materialize busybox "$busybox_cache_key" "$busybox_status" "$BUSYBOX_OUTPUT" "$RUN/components/busybox"
component_materialize musl "$musl_cache_key" "$musl_status" "$MUSL_OUTPUT" "$RUN/components/musl"
component_materialize wpa-supplicant "$wpa_cache_key" "$wpa_status" "$WPA_OUTPUT" "$RUN/components/wpa-supplicant"
component_materialize connectivity "$connectivity_cache_key" "$connectivity_status" "$CONNECTIVITY_HELPERS" "$RUN/components/connectivity"
component_materialize audio-tools "$audio_tools_cache_key" "$audio_tools_status" "$AUDIO_TOOLS_DIR" "$RUN/components/audio-tools"
BUSYBOX_OUTPUT="$RUN/components/busybox"
MUSL_OUTPUT="$RUN/components/musl"
MUSL_LOADER="$MUSL_OUTPUT/ld-musl-armhf.so.1"
WPA_OUTPUT="$RUN/components/wpa-supplicant"
WPA_SUPPLICANT="$WPA_OUTPUT/wpa_supplicant"
CONNECTIVITY_HELPERS="$RUN/components/connectivity"
AUDIO_TOOLS_DIR="$RUN/components/audio-tools"
install -m 0644 "$BUSYBOX_OUTPUT/busybox-source.json" "$RUN/busybox-source.json"
install -m 0644 "$MUSL_OUTPUT/musl-source.json" "$RUN/musl-source.json"
install -m 0644 "$WPA_OUTPUT/wpa-supplicant-source.json" "$RUN/wpa-supplicant-source.json"
install -m 0644 "$CONNECTIVITY_HELPERS/connectivity-source.json" "$RUN/connectivity-source.json"
install -m 0644 "$AUDIO_TOOLS_DIR/tinyalsa-source.json" "$RUN/tinyalsa-source.json"
install -m 0644 "$GENERATED_ROOT/busybox-build.log" "$RUN/busybox-build.log"
install -m 0644 "$GENERATED_ROOT/musl-build.log" "$RUN/musl-build.log"
install -m 0644 "$GENERATED_ROOT/wpa-supplicant-build.log" "$RUN/wpa-supplicant-build.log"
install -m 0644 "$GENERATED_ROOT/connectivity-build.log" "$RUN/connectivity-build.log"
install -m 0644 "$GENERATED_ROOT/audio-tools-build.log" "$RUN/audio-tools-build.log"
if [[ -n "$KERNEL_ZIMAGE_OVERRIDE" || -n "$KERNEL_SYSTEM_MAP_OVERRIDE" ]]; then
  [[ -n "$KERNEL_ZIMAGE_OVERRIDE" && -n "$KERNEL_ZIMAGE_OVERRIDE_SHA256" &&
     -n "$KERNEL_SYSTEM_MAP_OVERRIDE" && -n "$KERNEL_SYSTEM_MAP_OVERRIDE_SHA256" ]] || {
    echo "ERROR: kernel parity requires zImage/System.map paths and hashes together" >&2; exit 1
  }
  [[ "$(sha256sum "$KERNEL_ZIMAGE_OVERRIDE" | awk '{print $1}')" == "$KERNEL_ZIMAGE_OVERRIDE_SHA256" ]] || {
    echo "ERROR: kernel zImage parity override hash mismatch" >&2; exit 1
  }
  [[ "$(sha256sum "$KERNEL_SYSTEM_MAP_OVERRIDE" | awk '{print $1}')" == "$KERNEL_SYSTEM_MAP_OVERRIDE_SHA256" ]] || {
    echo "ERROR: kernel System.map parity override hash mismatch" >&2; exit 1
  }
  cp -- "$KERNEL_ZIMAGE_OVERRIDE" "$RUN/$KERNEL_IMAGE_NAME"
  cp -- "$KERNEL_SYSTEM_MAP_OVERRIDE" "$RUN/System.map"
  zsha="$KERNEL_ZIMAGE_OVERRIDE_SHA256"
  mapsha="$KERNEL_SYSTEM_MAP_OVERRIDE_SHA256"
else
  cp -- "$ZIMAGE_BUILD" "$RUN/$KERNEL_IMAGE_NAME"
  cp -- "$SYSMAP_BUILD" "$RUN/System.map"
fi
cp -- "$KERNEL_DTB" "$RUN/$KERNEL_DTB_FILE"
cp -- "$KERNEL_OUT/.config" "$RUN/kernel.config"
kernel_config_sha="$(sha256sum "$RUN/kernel.config" | awk '{print $1}')"
echo "kernel_config_sha256=$kernel_config_sha"

echo "=== rebuilding or restoring static ARM32 OTA control library ==="
LIBSODIUM_BUILDER="$TOOLS_DIR/ota/build_libsodium.sh"
[[ -x "$LIBSODIUM_BUILDER" ]] || { echo "ERROR: libsodium builder is missing or not executable" >&2; exit 1; }
libsodium_cache_key="$(component_cache_key libsodium \
  --tree "platform-ota=$TOOLS_DIR/ota" --value "toolchain=$CORE_TOOLCHAIN_KEY" \
  --file "source-archive=$LIBSODIUM_SOURCE_ARCHIVE")"
libsodium_status=rebuilt
if ! component_cache_restore libsodium "$libsodium_cache_key" "$LIBSODIUM_OUTPUT"; then
  "$LIBSODIUM_BUILDER" --archive "$LIBSODIUM_SOURCE_ARCHIVE" --output "$LIBSODIUM_OUTPUT" \
    --cc "$OTA_MUSL_CC" --ar "${MUSL_CROSS_PREFIX}ar" --ranlib "${MUSL_CROSS_PREFIX}ranlib" \
    --sysroot "$OTA_MUSL_SYSROOT" --native-root "$OTA_MUSL_NATIVE_ROOT" | tee "$RUN/libsodium-build.log"
  component_cache_store libsodium "$libsodium_cache_key" "$LIBSODIUM_OUTPUT"
else
  libsodium_status=hit
  printf 'component_cache_hit=libsodium\n' >"$RUN/libsodium-build.log"
fi
component_materialize libsodium "$libsodium_cache_key" "$libsodium_status" "$LIBSODIUM_OUTPUT" "$RUN/components/libsodium"
LIBSODIUM_OUTPUT="$RUN/components/libsodium"
OTA_SODIUM_ROOT="$LIBSODIUM_OUTPUT"
OTA_SODIUM_A="$OTA_SODIUM_ROOT/lib/libsodium.a"
install -m 0644 "$LIBSODIUM_OUTPUT/libsodium-source.json" "$RUN/libsodium-source.json"
OTA_CONTROL_STAGE="$RUN/ota-control-stage"
# Lidar compiles the shared bootctl with its own layout code enabled. The
# target value keeps its cache entry separate from radar and biscuit.
OTA_CONTROL_VARIANT=
OTA_CONTROL_CACHE_ARGS=()
OTA_CONTROL_DEFINE_ARGS=()
if [[ "$TARGET" == lidar ]]; then
  OTA_CONTROL_VARIANT=-lidar
  OTA_CONTROL_STAGE="$RUN/ota-control-stage-lidar"
  OTA_CONTROL_CACHE_ARGS=(--value "target=lidar")
  OTA_CONTROL_DEFINE_ARGS=(-DLIBREECHO_TARGET_LIDAR)
fi
ota_control_cache_key="$(component_cache_key ota-control \
  --tree "platform-ota=$OTA_DIR" --value "core-toolchain=$CORE_TOOLCHAIN_KEY" \
  --tree "libsodium=$OTA_SODIUM_ROOT" --file "ota-musl-cc=$OTA_MUSL_CC" \
  --file "audio-cc=$AUDIO_CC" --file "public-key=$OTA_PUBLIC_KEY" \
  --value "target=arm32-static" "${OTA_CONTROL_CACHE_ARGS[@]}")"
ota_control_status=rebuilt
rm -rf "$OTA_CONTROL_STAGE" "$RUN/components/ota-control$OTA_CONTROL_VARIANT"
if ! component_cache_restore ota-control "$ota_control_cache_key" "$OTA_CONTROL_STAGE"; then
  mkdir -p "$OTA_CONTROL_STAGE"
  env LD_LIBRARY_PATH="$OTA_MUSL_NATIVE_ROOT/usr/lib" \
    "$OTA_MUSL_CC" --sysroot="$OTA_MUSL_SYSROOT" \
    -Os -ffunction-sections -fdata-sections -Wl,--gc-sections,-s \
    -Wall -Wextra -Werror "${OTA_CONTROL_DEFINE_ARGS[@]}" \
    -o "$OTA_CONTROL_STAGE/libreecho-bootctl" "$OTA_DIR/libreecho_bootctl.c"
  env LD_LIBRARY_PATH="$OTA_MUSL_NATIVE_ROOT/usr/lib:$OTA_MUSL_NATIVE_ROOT/lib" \
    "$AUDIO_CC" --sysroot="$OTA_MUSL_SYSROOT" \
    -Os -ffunction-sections -fdata-sections -static -no-pie \
    -Wl,--gc-sections,-s -Wall -Wextra -Werror \
    -I"$OTA_SODIUM_ROOT/include" -o "$OTA_CONTROL_STAGE/libreecho-update-verify" \
    "$OTA_DIR/libreecho_update_verify.c" "$OTA_SODIUM_A" -lpthread
  component_cache_store ota-control "$ota_control_cache_key" "$OTA_CONTROL_STAGE"
else
  ota_control_status=hit
fi
component_materialize ota-control "$ota_control_cache_key" "$ota_control_status" \
  "$OTA_CONTROL_STAGE" "$RUN/components/ota-control$OTA_CONTROL_VARIANT"
rm -rf "$OTA_CONTROL_STAGE"
OTA_CONTROL_OUTPUT="$RUN/components/ota-control$OTA_CONTROL_VARIANT"
OTA_BOOTCTL="$OTA_CONTROL_OUTPUT/libreecho-bootctl"
OTA_VERIFIER="$OTA_CONTROL_OUTPUT/libreecho-update-verify"
[[ -f "$OTA_BOOTCTL" && -f "$OTA_VERIFIER" ]] || {
  echo "ERROR: OTA control cache payload is incomplete" >&2; exit 1
}
ota_bootctl_sha="$(sha256sum "$OTA_BOOTCTL" | awk '{print $1}')"
ota_verifier_sha="$(sha256sum "$OTA_VERIFIER" | awk '{print $1}')"
ota_public_key_sha="$(sha256sum "$OTA_PUBLIC_KEY" | awk '{print $1}')"

echo "=== building or restoring source-pinned ARM32 adbd ==="
[[ -x "$ADBD_BUILDER" ]] || { echo "ERROR: adbd builder is missing or not executable" >&2; exit 1; }
adbd_cache_key="$(component_cache_key adbd \
  --tree "aosp-system-core=$ADBD_SOURCE" --tree "linux-uapi=$ADBD_KERNEL_HEADERS" \
  --value "core-toolchain=$CORE_TOOLCHAIN_KEY" --tree "adbd-tooling=$TOOLS_DIR/adbd" \
  --file "ota-musl-cc=$OTA_MUSL_CC" --value "target=arm32-static" \
  --value "tcp_port=$ADBD_TCP_PORT")"
ADBD_STAGE="$RUN/adbd-stage"
adbd_status=rebuilt
rm -rf "$ADBD_STAGE" "$RUN/components/adbd"
if ! component_cache_restore adbd "$adbd_cache_key" "$ADBD_STAGE"; then
  mkdir -p "$ADBD_STAGE"
  env LD_LIBRARY_PATH="$OTA_MUSL_NATIVE_ROOT/usr/lib" \
    "$ADBD_BUILDER" --source "$ADBD_SOURCE" --output "$ADBD_STAGE" \
    --cc "$OTA_MUSL_CC" --sysroot "$OTA_MUSL_SYSROOT" \
    --kernel-headers "$ADBD_KERNEL_HEADERS" \
    --tcp-port "$ADBD_TCP_PORT" | tee "$RUN/adbd-build.log"
  component_cache_store adbd "$adbd_cache_key" "$ADBD_STAGE"
else
  adbd_status=hit
  printf 'component_cache_hit=adbd\n' >"$RUN/adbd-build.log"
fi
component_materialize adbd "$adbd_cache_key" "$adbd_status" \
  "$ADBD_STAGE" "$RUN/components/adbd"
rm -rf "$ADBD_STAGE"
ADBD_OUTPUT="$RUN/components/adbd"
ADBD_BINARY="$ADBD_OUTPUT/adbd"
ADBD_METADATA="$ADBD_OUTPUT/adbd-source.json"
[[ -f "$ADBD_BINARY" && -f "$ADBD_METADATA" ]] || {
  echo "ERROR: source-built adbd output is incomplete" >&2; exit 1;
}
adbd_sha="$(sha256sum "$ADBD_BINARY" | awk '{print $1}')"
echo "adbd_sha256=$adbd_sha"

echo "=== building static ARM32 LibreEcho-UI bundle ==="
UI_BUILDER="$TOOLS_DIR/ui/build_ui_bundle.sh"
[[ -x "$UI_BUILDER" ]] || {
  echo "ERROR: UI bundle builder is missing or not executable: $UI_BUILDER" >&2
  exit 1
}
UI_TOOLCHAIN_KEY="$(component_cache_key ui-armhf-toolchain \
  --value "target=arm-linux-gnueabihf" \
  --file "gcc=${UI_CROSS}gcc" --file "gxx=${UI_CROSS}g++" \
  --file "ar=${UI_CROSS}ar" --file "ranlib=${UI_CROSS}ranlib" \
  --file "strip=${UI_CROSS}strip" --file "nm=${UI_CROSS}nm" \
  --file "ld=${UI_CROSS}ld" --file "objcopy=${UI_CROSS}objcopy" \
  --file "readelf=${UI_CROSS}readelf" \
  --tree "runtime-sysroot=$CORE_RUNTIME_SYSROOT" \
  --tree "gcc-runtime=$CORE_GCC_LIBDIR")"
record_component_identity ui-armhf-toolchain "$UI_TOOLCHAIN_KEY"

# --- mbedtls-arm32 component block
# The production UI bundle must link the pinned ARM32 Mbed TLS prefix: without
# it the UI Makefile silently selects src/tls_stub.c and the shipped Web UI
# advertises an HTTPS toggle that can never listen (LibreEcho-UI#250, Platform
# #164).  Every pinned input is validated before anything is built, cached, or
# materialised, and the resulting component identity is bound into the UI
# bundle cache key below so a cached stub bundle can never satisfy a production
# build.  Source acquisition stays with the reviewed public-input inventory;
# this block never downloads anything.
echo "=== building or restoring pinned ARM32 Mbed TLS for the UI bundle ==="
MBEDTLS_OUTPUT="$RUN/components/mbedtls-arm32"
MBEDTLS_STAGE="$RUN/mbedtls-stage"
MBEDTLS_METADATA="$MBEDTLS_OUTPUT/mbedtls-source.json"
mbedtls_version=
mbedtls_lock_sha256=
mbedtls_lock_target=
mbedtls_target=arm-linux-gnueabihf-static
mbedtls_input_error=0
mbedtls_reject() {
  echo "ERROR: $1" >&2
  mbedtls_input_error=1
}
[[ -f "$MBEDTLS_SOURCE_LOCK" && ! -L "$MBEDTLS_SOURCE_LOCK" ]] ||
  mbedtls_reject "missing pinned mbedTLS source lock: $MBEDTLS_SOURCE_LOCK"
[[ -x "$MBEDTLS_BUILDER" ]] ||
  mbedtls_reject "mbedTLS builder is missing or not executable: $MBEDTLS_BUILDER"
[[ -f "$MBEDTLS_SOURCE_ARCHIVE" && ! -L "$MBEDTLS_SOURCE_ARCHIVE" ]] ||
  mbedtls_reject "missing pinned mbedTLS source archive: $MBEDTLS_SOURCE_ARCHIVE"
[[ -x "$MBEDTLS_BUILD_PYTHON" ]] ||
  mbedtls_reject "pinned mbedTLS build interpreter is unavailable: $MBEDTLS_BUILD_PYTHON"
((mbedtls_input_error == 0)) || exit 1
# The Platform lock is the packaging contract for the archive, its target, and
# the build requirements the pinned interpreter must satisfy.
mbedtls_lock_record=
if ! mbedtls_lock_record="$(python3 -B - "$MBEDTLS_SOURCE_LOCK" <<'PY'
import json
import sys

lock = json.load(open(sys.argv[1], encoding="utf-8"))
fields = []
for name in ("version", "source_sha256", "target"):
    value = lock.get(name)
    if not isinstance(value, str) or not value:
        raise SystemExit(f"missing {name}")
    fields.append(value)
print("\t".join(fields))
PY
)"; then
  mbedtls_reject "the pinned mbedTLS source lock is unreadable: $MBEDTLS_SOURCE_LOCK"
else
  mbedtls_version="${mbedtls_lock_record%%$'\t'*}"
  mbedtls_lock_remainder="${mbedtls_lock_record#*$'\t'}"
  mbedtls_lock_sha256="${mbedtls_lock_remainder%%$'\t'*}"
  mbedtls_lock_target="${mbedtls_lock_remainder#*$'\t'}"
fi
((mbedtls_input_error == 0)) || exit 1
[[ "$mbedtls_lock_target" == "$mbedtls_target" ]] ||
  mbedtls_reject "pinned mbedTLS source lock targets $mbedtls_lock_target, not $mbedtls_target"
((mbedtls_input_error == 0)) || exit 1
mbedtls_archive_sha="$(sha256sum "$MBEDTLS_SOURCE_ARCHIVE" | awk '{print $1}')"
[[ "$mbedtls_archive_sha" == "$mbedtls_lock_sha256" ]] || {
  echo "ERROR: mbedTLS source archive $MBEDTLS_SOURCE_ARCHIVE does not match the pinned source lock" >&2
  exit 1
}
# The builder regenerates its sources with this interpreter, so the installed
# dependency closure is part of the component identity: a prefix produced by a
# different jinja2/jsonschema set must never satisfy this key.
mbedtls_interpreter_identity=
if ! mbedtls_interpreter_identity="$("$MBEDTLS_BUILD_PYTHON" -B - <<'PY'
import importlib.metadata as metadata
import platform

records = ["python==" + platform.python_version()]
for distribution in metadata.distributions():
    name = distribution.metadata["Name"]
    if name:
        records.append(f"{name}=={distribution.version}")
print("\n".join(sorted(records)))
PY
)"; then
  echo "ERROR: the pinned mbedTLS build interpreter cannot report its closure: $MBEDTLS_BUILD_PYTHON" >&2
  exit 1
fi
[[ -n "$mbedtls_interpreter_identity" ]] || {
  echo "ERROR: the pinned mbedTLS build interpreter reported an empty closure: $MBEDTLS_BUILD_PYTHON" >&2
  exit 1
}
mbedtls_interpreter_sha="$(printf '%s\n' "$mbedtls_interpreter_identity" | sha256sum | awk '{print $1}')"
mbedtls_cache_key="$(component_cache_key mbedtls-arm32 \
  --tree "platform-mbedtls=$TOOLS_DIR/mbedtls" \
  --file "builder=$MBEDTLS_BUILDER" \
  --file "source-lock=$MBEDTLS_SOURCE_LOCK" \
  --file "source-archive=$MBEDTLS_SOURCE_ARCHIVE" \
  --file "cross-gcc=${UI_CROSS}gcc" --file "cross-ar=${UI_CROSS}ar" \
  --value "version=$mbedtls_version" \
  --value "source_sha256=$mbedtls_archive_sha" \
  --value "target=$mbedtls_target" \
  --value "build-interpreter=$mbedtls_interpreter_sha" \
  --value "ui-toolchain=$UI_TOOLCHAIN_KEY" \
  --value "core-toolchain=$CORE_TOOLCHAIN_KEY")"
record_component_identity mbedtls-arm32 "$mbedtls_cache_key"
rm -rf "$MBEDTLS_STAGE" "$MBEDTLS_OUTPUT"
mbedtls_status=rebuilt
if ! component_cache_restore mbedtls-arm32 "$mbedtls_cache_key" "$MBEDTLS_STAGE"; then
  # The builder owns creation of the prefix at --output and refuses a path that
  # already exists, so do not pre-create it here: an existing directory (from
  # `mkdir -p`, or a leftover from an earlier attempt in the same run) makes the
  # build refuse before it starts.
  "$MBEDTLS_BUILDER" --archive "$MBEDTLS_SOURCE_ARCHIVE" \
    --output "$MBEDTLS_STAGE" --cc "${UI_CROSS}gcc" \
    --python "$MBEDTLS_BUILD_PYTHON" --jobs "$JOBS" \
    | tee "$RUN/mbedtls-build.log"
  component_cache_store mbedtls-arm32 "$mbedtls_cache_key" "$MBEDTLS_STAGE"
else
  mbedtls_status=hit
  printf 'component_cache_hit=mbedtls-arm32\n' >"$RUN/mbedtls-build.log"
fi
component_materialize mbedtls-arm32 "$mbedtls_cache_key" "$mbedtls_status" \
  "$MBEDTLS_STAGE" "$MBEDTLS_OUTPUT"
rm -rf "$MBEDTLS_STAGE"
for mbedtls_archive in libmbedcrypto.a libmbedx509.a libmbedtls.a; do
  [[ -f "$MBEDTLS_OUTPUT/lib/$mbedtls_archive" ]] || {
    echo "ERROR: mbedTLS prefix is incomplete: $MBEDTLS_OUTPUT/lib/$mbedtls_archive" >&2
    exit 1
  }
done
# The source record lives inside the materialised prefix and is copied beside
# the other component records so the run keeps its own provenance copy.
[[ -f "$MBEDTLS_METADATA" && ! -L "$MBEDTLS_METADATA" ]] || {
  echo "ERROR: mbedTLS source record is missing inside the prefix: $MBEDTLS_METADATA" >&2
  exit 1
}
install -m 0644 "$MBEDTLS_METADATA" "$RUN/mbedtls-source.json"
echo "mbedtls_component_key=$mbedtls_cache_key"
echo "mbedtls_source_sha256=$mbedtls_archive_sha"
# --- end mbedtls-arm32 component block ---
ui_bundle_cache_key="$(component_cache_key ui-bundle \
  --value "payload_layout=bundle-relink-v1" \
  --value "ui_head=$ui_commit" --value "ui_diff=$ui_diff_sha" \
  --value "ui_toolchain=$UI_TOOLCHAIN_KEY" \
  --file "builder=$UI_BUILDER" \
  --file "ui-musl-gcc=$AUDIO_CC" \
  --value "ui_mbedtls=$mbedtls_cache_key" \
  --file "opus-builder=$TOOLS_DIR/ui/build_opus.sh" \
  --file "opus-lock=$TOOLS_DIR/ui/opus/SOURCE.lock" \
  --file "ogg-source=$OPUS_ARCHIVES_DIR/libogg-1.3.5.tar.gz" \
  --file "opus-source=$OPUS_ARCHIVES_DIR/opus-1.4.tar.gz" \
  --file "opusfile-source=$OPUS_ARCHIVES_DIR/opusfile-0.12.tar.gz" \
  --value "cross_target=armhf" --value "musl_cc_target=armhf" \
  --value "target=${LIBREECHO_TARGET:-radar_puffin}" \
  --value "core-toolchain=$CORE_TOOLCHAIN_KEY" --value "service_profile=$SERVICE_PROFILE")"
UI_BUNDLE_STAGE="$RUN/ui-bundle-stage"
rm -rf "$UI_BUNDLE_STAGE" "$RUN/components/ui-bundle"
ui_bundle_status=rebuilt
if ! component_cache_restore ui-bundle "$ui_bundle_cache_key" "$UI_BUNDLE_STAGE"; then
  mkdir -p "$UI_BUNDLE_STAGE"
  LIBREECHO_UI_CROSS_COMPILE="$UI_CROSS" \
  LIBREECHO_UI_MBEDTLS_ROOT="$MBEDTLS_OUTPUT" \
  LIBREECHO_OPUS_ARCHIVES_DIR="$OPUS_ARCHIVES_DIR" \
  LIBREECHO_OPUS_CC="${UI_CROSS}gcc" \
  LIBREECHO_OPUS_AR="${UI_CROSS}ar" \
  LIBREECHO_UI_MUSL_NATIVE_ROOT="$OTA_MUSL_NATIVE_ROOT" \
  LIBREECHO_UI_MUSL_SYSROOT="$OTA_MUSL_SYSROOT" \
  LIBREECHO_UI_MUSL_CC="$AUDIO_CC" \
  LIBREECHO_UI_MUSL_NATIVE_LIB="$OTA_MUSL_NATIVE_ROOT/usr/lib" \
    "$UI_BUILDER" "$UI_SOURCE" "$UI_BUNDLE_STAGE/bundle" | tee "$RUN/ui-build.log"
  mkdir -p "$UI_BUNDLE_STAGE/relink"
  ui_relink_count=0
  while IFS= read -r -d '' ui_relink_input; do
    ui_relink_relative="${ui_relink_input#"$UI_SOURCE/build/"}"
    install -D -m 0644 "$ui_relink_input" \
      "$UI_BUNDLE_STAGE/relink/$ui_relink_relative"
    ui_relink_count=$((ui_relink_count + 1))
  done < <(find "$UI_SOURCE/build" -type f \( -name '*.o' -o -name '*.a' \) -print0)
  ((ui_relink_count > 0)) || {
    echo "ERROR: UI bundle build produced no relink objects" >&2
    exit 1
  }
  require_relink_tree "$UI_BUNDLE_STAGE/relink" "UI bundle"
  component_cache_store ui-bundle "$ui_bundle_cache_key" "$UI_BUNDLE_STAGE"
else
  ui_bundle_status=hit
  printf 'component_cache_hit=ui-bundle\n' >"$RUN/ui-build.log"
fi
component_materialize ui-bundle "$ui_bundle_cache_key" "$ui_bundle_status" \
  "$UI_BUNDLE_STAGE" "$RUN/components/ui-bundle"
rm -rf "$UI_BUNDLE_STAGE"
UI_BUNDLE="$RUN/components/ui-bundle/bundle"
UI_RELINK="$RUN/components/ui-bundle/relink"
UI_MANIFEST="$UI_BUNDLE/share/libreecho/ui-manifest.txt"
[[ -f "$UI_MANIFEST" && -d "$UI_RELINK" ]] || {
  echo "ERROR: UI cache payload is missing bundle or relink output" >&2
  exit 1
}
require_relink_tree "$UI_RELINK" "UI bundle"
# build_ui_bundle records the source identity captured before its clean build.
# Preserve that same pre-build pin from run creation; recapturing afterward
# would hash generated untracked objects rather than the staged source state.
ui_manifest_sha="$(sha256sum "$UI_MANIFEST" | awk '{print $1}')"
echo "ui_commit=$ui_commit"
echo "ui_diff_sha256=$ui_diff_sha"
echo "ui_manifest_sha256=$ui_manifest_sha"
# Feature daemons must never inherit arbitrary objects from the external UI
# checkout after a UI-bundle cache hit.  Rebuild their dependency graph from a
# clean generated tree, then snapshot the final relink closure into this run.
rm -rf "$UI_SOURCE/build"

AGENT_DAEMON=
TTS_DAEMON=
WAKE_DAEMON=
STT_DAEMON=
ASSISTANT_CURL=
ASSISTANT_CURL_LICENSE=
if [[ "$FEATURES_ENABLED" == 1 ]]; then
echo "=== building static ARM32 streamed assistant daemon ==="
make -C "$UI_SOURCE" CROSS_COMPILE="$UI_CROSS" CC=gcc LDFLAGS=-static \
  build/libreecho-agentd | tee "$RUN/assistant-daemon-build.log"
AGENT_DAEMON="$UI_SOURCE/build/libreecho-agentd"
[[ -f "$AGENT_DAEMON" && ! -L "$AGENT_DAEMON" ]] || {
  echo "ERROR: assistant daemon build did not produce the binary" >&2
  exit 1
}

echo "=== building static ARM32 neural TTS daemon ==="
make -C "$UI_SOURCE" CROSS_COMPILE="$UI_CROSS" CC=gcc \
  SHERPA_PREFIX="$SHERPA_PREFIX" ORT_BUILD="$ORT_BUILD" ORT_PREFIX="$ORT_PREFIX" \
  RE2_ARCHIVE="$ORT_PREFIX/lib/libre2.a" \
  ESPEAK_SRC="$ESPEAK_SOURCE" FLITE_SRC="$FLITE_SOURCE" \
  SPEEX_PREFIX="$SPEEX_PREFIX" ARM_SPEEX_PREFIX="$SPEEX_PREFIX" \
  build/libreecho-ttsd-sherpa | tee "$RUN/tts-daemon-build.log"
TTS_DAEMON="$UI_SOURCE/build/libreecho-ttsd-sherpa"
[[ -f "$TTS_DAEMON" && ! -L "$TTS_DAEMON" ]] || {
  echo "ERROR: neural TTS build did not produce the daemon" >&2
  exit 1
}

if [[ "$WAKEWORD_ENABLED" == 1 ]]; then
  echo "=== restoring or building microWakeWord TFLite Micro runtime ==="
  WAKE_TFLM_BUILDER="$TOOLS_DIR/wakeword/build_micro_wake_word.sh"
  [[ -x "$WAKE_TFLM_BUILDER" ]] || {
    echo "ERROR: microWakeWord runtime builder is missing: $WAKE_TFLM_BUILDER" >&2
    exit 1
  }
  wake_tflm_commit="$(git -C "$WAKE_TFLM_SOURCE" rev-parse HEAD)"
  # The pinned commit misses a local TFLM override, and the models themselves
  # are inputs to the packaged payload; both must move the cache identity.
  wake_tflm_state="$(source_state_sha256 "$WAKE_TFLM_SOURCE")"
  wake_tflm_cache_key="$(component_cache_key wake-tflm \
    --value "contract=micro-wake-word-tflm-v2" \
    --value "tflm_commit=$wake_tflm_commit" \
    --value "tflm_state=$wake_tflm_state" \
    --value "jobs=$JOBS" --value "ui_toolchain=$UI_TOOLCHAIN_KEY" \
    --tree "platform-wakeword=$TOOLS_DIR/wakeword" \
    --tree "tflite-micro-source=$WAKE_TFLM_SOURCE" \
    --tree "micro-wake-word-models=$WAKE_TFLM_MODELS_ROOT" \
    --tree "flatbuffers-source=$WAKE_TFLM_FLATBUFFERS_SOURCE" \
    --tree "kissfft-source=$WAKE_TFLM_KISSFFT_SOURCE" \
    --tree "eyalroz-printf-source=$WAKE_TFLM_PRINTF_SOURCE" \
    --file "host-make=$(command -v make)" \
    --file "host-python=$(command -v python3)" \
    --file "host-patch=$(command -v patch)")"
  WAKE_TFLM_STAGE="$RUN/wake-tflm-stage"
  rm -rf "$WAKE_TFLM_STAGE" "$RUN/components/wake-tflm"
  wake_tflm_status=rebuilt
  if component_cache_restore wake-tflm "$wake_tflm_cache_key" "$WAKE_TFLM_STAGE"; then
    wake_tflm_status=hit
    printf 'component_cache_hit=wake-tflm\n' >"$RUN/wake-tflm-build.log"
  else
    mkdir -p "$WAKE_TFLM_STAGE/models"
    "$WAKE_TFLM_BUILDER" \
      --tflm-source "$WAKE_TFLM_SOURCE" --tflm-commit "$wake_tflm_commit" \
      --flatbuffers-source "$WAKE_TFLM_FLATBUFFERS_SOURCE" \
      --kissfft-source "$WAKE_TFLM_KISSFFT_SOURCE" \
      --eyalroz-printf-source "$WAKE_TFLM_PRINTF_SOURCE" \
      --output "$WAKE_TFLM_STAGE/prefix" \
      --toolchain "$UI_CROSS" --jobs "$JOBS" | tee "$RUN/wake-tflm-build.log"
    [[ -f "$WAKE_TFLM_STAGE/prefix/lib/libtflm-micro.a" && \
       -f "$WAKE_TFLM_STAGE/prefix/lib/libmicrowakeword-frontend.a" ]] || {
      echo "ERROR: microWakeWord runtime build did not produce both archives" >&2
      exit 1
    }
    for wake_model in alexa okay_nabu hey_jarvis hey_mycroft vad; do
      install -D -m 0644 "$WAKE_TFLM_MODELS_ROOT/$wake_model.tflite" \
        "$WAKE_TFLM_STAGE/models/$wake_model/$wake_model.tflite"
      install -D -m 0644 "$WAKE_TFLM_MODELS_ROOT/$wake_model.json" \
        "$WAKE_TFLM_STAGE/models/$wake_model/$wake_model.json"
    done
    component_cache_store wake-tflm "$wake_tflm_cache_key" "$WAKE_TFLM_STAGE"
  fi
  component_materialize wake-tflm "$wake_tflm_cache_key" "$wake_tflm_status" \
    "$WAKE_TFLM_STAGE" "$RUN/components/wake-tflm"
  rm -rf "$WAKE_TFLM_STAGE"
  WAKE_TFLM_PREFIX="$RUN/components/wake-tflm/prefix"
  export WAKE_TFLM_PREFIX
  export WAKE_TFLM_INCLUDE="$WAKE_TFLM_PREFIX/include"
  export WAKE_TFLM_LIB="$WAKE_TFLM_PREFIX/lib/libtflm-micro.a"
  export WAKE_TFLM_FRONTEND_LIB="$WAKE_TFLM_PREFIX/lib/libmicrowakeword-frontend.a"
  export WAKE_MWW_MODELS="$RUN/components/wake-tflm/models"
  [[ -f "$WAKE_TFLM_LIB" && -f "$WAKE_TFLM_FRONTEND_LIB" && \
     -d "$WAKE_MWW_MODELS" ]] || {
    echo "ERROR: materialized microWakeWord runtime is incomplete" >&2
    exit 1
  }
  for wake_model in alexa okay_nabu hey_jarvis hey_mycroft vad; do
    for wake_suffix in tflite json; do
      wake_file="$WAKE_MWW_MODELS/$wake_model/$wake_model.$wake_suffix"
      [[ -f "$wake_file" && ! -L "$wake_file" ]] || {
        echo "ERROR: materialized microWakeWord model is incomplete: $wake_file" >&2
        exit 1
      }
    done
  done

  echo "=== restoring or building ARM32 dual-engine wakeword dependencies ==="
  WAKE_RUNTIME_BUILDER="$TOOLS_DIR/wakeword/build_runtime.sh"
  [[ -x "$WAKE_RUNTIME_BUILDER" ]] || {
    echo "ERROR: wakeword runtime builder is missing: $WAKE_RUNTIME_BUILDER" >&2
    exit 1
  }
  # The staged ExecuTorch tree has no .git (archive-staged, digest-pinned with
  # each submodule in the public inputs), so its whole content is the key.
  wake_et_cache_key="$(component_cache_key wake-et \
    --value "contract=executorch-xnnpack-static-install-v1" \
    --value "jobs=$JOBS" --value "ui_toolchain=$UI_TOOLCHAIN_KEY" \
    --tree "executorch-source=$WAKE_ET_SOURCE" \
    --tree "platform-wakeword=$TOOLS_DIR/wakeword" \
    --file "host-cmake=$(command -v cmake)" --file "host-make=$(command -v make)" \
    --file "host-python=$(command -v python3)" \
    --file "host-flock=$(command -v flock)")"
  wake_runtime_cache_key="$(component_cache_key wake-runtime \
    --value "contract=daemon-relink-speex-dual-wake-v1" --value "wake_et=$wake_et_cache_key" \
    --value "wake_tflm=$wake_tflm_cache_key" \
    --value "jobs=$JOBS" --value "ui_toolchain=$UI_TOOLCHAIN_KEY" \
    --value "ui_head=$ui_commit" --value "ui_diff=$ui_diff_sha" \
    --tree "platform-wakeword=$TOOLS_DIR/wakeword" \
    --file "speex-source=$WAKE_SPEEX_ARCHIVE" \
    --file "ui-makefile=$UI_SOURCE/Makefile" \
    --file "mel-program=$WAKE_PTE_DIR/melspectrogram.pte" \
    --file "embedding-program=$WAKE_PTE_DIR/embedding.pte" \
    --file "mel-model=$WAKE_MEL_MODEL" --file "embedding-model=$WAKE_EMBEDDING_MODEL" \
    --file "classifier-model=$WAKE_CLASSIFIER_MODEL" \
    --file "host-cmake=$(command -v cmake)" --file "host-make=$(command -v make)" \
    --file "host-python=$(command -v python3)" --file "host-autoconf=$(command -v autoconf)" \
    --file "host-automake=$(command -v automake)" \
    --file "host-libtoolize=$(command -v libtoolize)" \
    --file "host-flock=$(command -v flock)")"

  WAKE_ET_WORK="$RUN/wake-et-working"
  WAKE_RUNTIME_STAGE="$RUN/wake-runtime-stage"
  WAKE_BUILD_ROOT="$RUN/wake-runtime-build"
  rm -rf "$WAKE_ET_WORK" "$WAKE_RUNTIME_STAGE" "$WAKE_BUILD_ROOT" \
    "$RUN/components/wake-et" "$RUN/components/wake-runtime"
  wake_et_status=rebuilt
  wake_et_ready=0
  if component_cache_restore wake-et "$wake_et_cache_key" "$WAKE_ET_WORK"; then
    wake_et_status=hit
    wake_et_ready=1
  fi

  wake_runtime_status=rebuilt
  wake_runtime_ready=0
  if [[ "$wake_et_ready" == 1 ]] && \
      component_cache_restore wake-runtime "$wake_runtime_cache_key" "$WAKE_RUNTIME_STAGE"; then
    wake_runtime_status=hit
    wake_runtime_ready=1
    printf 'component_cache_hit=wake-runtime\n' >"$RUN/wakeword-daemon-build.log"
  fi

  if [[ "$wake_runtime_ready" != 1 ]]; then
    mkdir -p "$WAKE_BUILD_ROOT/wakeword"
    # The builder reuses an install already present at <build>/install and
    # builds ExecuTorch only when it is missing.
    WAKE_ET_BUILD="$WAKE_BUILD_ROOT/executorch-wake"
    if [[ "$wake_et_ready" == 1 ]]; then
      mkdir -p "$WAKE_ET_BUILD"
      cp -a -- "$WAKE_ET_WORK" "$WAKE_ET_BUILD/install"
    fi
    WAKE_SPEEX_BUILD="$WAKE_BUILD_ROOT/speexdsp-arm32"
    WAKE_DAEMON_BUILD="$WAKE_BUILD_ROOT/wakeword/libreecho-waked"
    LIBREECHO_WAKE_CROSS="$UI_CROSS" JOBS="$JOBS" \
      LIBREECHO_WAKE_PTE_DIR="$WAKE_PTE_DIR" \
      LIBREECHO_WAKE_MWW_PREFIX="$WAKE_TFLM_PREFIX" \
      WAKE_TFLM_INCLUDE="$WAKE_TFLM_INCLUDE" \
      WAKE_TFLM_LIB="$WAKE_TFLM_LIB" \
      WAKE_TFLM_FRONTEND_LIB="$WAKE_TFLM_FRONTEND_LIB" \
      LIBREECHO_WAKE_RELINK_OUTPUT="$WAKE_BUILD_ROOT/wakeword/relink" \
      "$WAKE_RUNTIME_BUILDER" "$UI_SOURCE" "$WAKE_ET_SOURCE" \
      "$WAKE_ET_BUILD" "$WAKE_SPEEX_ARCHIVE" "$WAKE_SPEEX_BUILD" \
      "$WAKE_DAEMON_BUILD" | tee "$RUN/wakeword-daemon-build.log"
    [[ -f "$WAKE_DAEMON_BUILD" && ! -L "$WAKE_DAEMON_BUILD" ]] || {
      echo "ERROR: wakeword runtime build did not produce the daemon" >&2
      exit 1
    }

    mkdir -p "$WAKE_RUNTIME_STAGE/wakeword"
    cp -a -- "$WAKE_BUILD_ROOT/wakeword/." "$WAKE_RUNTIME_STAGE/wakeword/"
    cp -a -- "$WAKE_SPEEX_BUILD" "$WAKE_RUNTIME_STAGE/speex-prefix"
    require_relink_tree "$WAKE_RUNTIME_STAGE/wakeword/relink" "wakeword"
    component_cache_store wake-runtime "$wake_runtime_cache_key" "$WAKE_RUNTIME_STAGE"

    if [[ "$wake_et_ready" != 1 ]]; then
      # Cache the static install (archives and headers) the daemon links and
      # relinks against, so a wake-et hit with a wake-runtime miss still has
      # the complete closure.
      for archive in \
          libxnnpack_backend.a libextension_module_static.a \
          libextension_data_loader.a libextension_flat_tensor.a \
          libextension_named_data_map.a libextension_tensor.a libexecutorch.a \
          libexecutorch_core.a libextension_threadpool.a libXNNPACK.a \
          libxnnpack-microkernels-prod.a libpthreadpool.a libcpuinfo.a \
          libflatccrt.a; do
        [[ -f "$WAKE_ET_BUILD/install/lib/$archive" && \
           ! -L "$WAKE_ET_BUILD/install/lib/$archive" ]] || {
          echo "ERROR: ExecuTorch archive is missing: $archive" >&2
          exit 1
        }
      done
      mkdir -p "$WAKE_ET_WORK"
      cp -a -- "$WAKE_ET_BUILD/install/lib" "$WAKE_ET_BUILD/install/include" \
        "$WAKE_ET_WORK/"
      component_cache_store wake-et "$wake_et_cache_key" "$WAKE_ET_WORK"
    fi
  fi

  component_materialize wake-et "$wake_et_cache_key" "$wake_et_status" \
    "$WAKE_ET_WORK" "$RUN/components/wake-et"
  component_materialize wake-runtime "$wake_runtime_cache_key" "$wake_runtime_status" \
    "$WAKE_RUNTIME_STAGE" "$RUN/components/wake-runtime"
  rm -rf "$WAKE_ET_WORK" "$WAKE_RUNTIME_STAGE" "$WAKE_BUILD_ROOT"
  WAKE_ET_PREFIX="$RUN/components/wake-et"
  WAKE_SPEEX_PREFIX="$RUN/components/wake-runtime/speex-prefix"
  WAKE_DAEMON="$RUN/components/wake-runtime/wakeword/libreecho-waked"
  [[ -f "$WAKE_DAEMON" && ! -L "$WAKE_DAEMON" && \
     -d "$RUN/components/wake-runtime/wakeword/relink" ]] || {
    echo "ERROR: materialized wakeword runtime is incomplete" >&2
    exit 1
  }
  require_relink_tree "$RUN/components/wake-runtime/wakeword/relink" "wakeword"
fi

echo "=== building static ARM32 English streaming STT daemon ==="
make -C "$UI_SOURCE" CROSS_COMPILE="$UI_CROSS" CC=gcc \
  SHERPA_PREFIX="$SHERPA_PREFIX" ORT_BUILD="$ORT_BUILD" ORT_PREFIX="$ORT_PREFIX" \
  RE2_ARCHIVE="$ORT_PREFIX/lib/libre2.a" \
  ESPEAK_SRC="$ESPEAK_SOURCE" FLITE_SRC="$FLITE_SOURCE" \
  SPEEX_PREFIX="$SPEEX_PREFIX" ARM_SPEEX_PREFIX="$SPEEX_PREFIX" \
  build/libreecho-sttd-sherpa-arm32 | tee "$RUN/stt-daemon-build.log"
STT_DAEMON="$UI_SOURCE/build/libreecho-sttd-sherpa-arm32"
[[ -f "$STT_DAEMON" && ! -L "$STT_DAEMON" ]] || {
  echo "ERROR: streaming STT build did not produce the daemon" >&2
  exit 1
}

echo "=== snapshotting run-local UI daemon relink closure ==="
UI_DAEMON_RELINK_STAGE="$RUN/ui-daemon-relink-stage"
rm -rf "$UI_DAEMON_RELINK_STAGE" "$RUN/components/ui-daemon-relink"
mkdir -p "$UI_DAEMON_RELINK_STAGE"
ui_daemon_relink_count=0
while IFS= read -r -d '' object; do
  relative=${object#"$UI_SOURCE/build/"}
  install -D -m 0644 "$object" "$UI_DAEMON_RELINK_STAGE/$relative"
  ui_daemon_relink_count=$((ui_daemon_relink_count + 1))
done < <(find "$UI_SOURCE/build" -type f \( -name '*.o' -o -name '*.a' \) -print0 | LC_ALL=C sort -z)
((ui_daemon_relink_count > 0)) || {
  echo "ERROR: UI daemon builds produced no relink objects" >&2
  exit 1
}
ui_daemon_relink_key="$(component_cache_key ui-daemon-relink \
  --value "ui_head=$ui_commit" --value "ui_diff=$ui_diff_sha" \
  --tree "ui-daemon-relink=$UI_DAEMON_RELINK_STAGE")"
component_materialize ui-daemon-relink "$ui_daemon_relink_key" rebuilt \
  "$UI_DAEMON_RELINK_STAGE" "$RUN/components/ui-daemon-relink"
rm -rf "$UI_DAEMON_RELINK_STAGE"

echo "=== building pinned minimal static ARM32 HTTPS client ==="
ASSISTANT_CURL_BUILDER="$TOOLS_DIR/assistant/build_curl.sh"
[[ -x "$ASSISTANT_CURL_BUILDER" ]] || {
  echo "ERROR: assistant curl builder is missing: $ASSISTANT_CURL_BUILDER" >&2
  exit 1
}
AIRPLAY_SYSROOT_KEY="$("$PIPELINE/ci/airplay-sysroot-key.sh" "$AIRPLAY_SYSROOT")"
record_component_identity airplay-sysroot "$AIRPLAY_SYSROOT_KEY"
ASSISTANT_CURL_STAGE="$RUN/assistant-curl-stage"
assistant_curl_cache_key="$(component_cache_key assistant-curl \
  --tree "platform-assistant=$TOOLS_DIR/assistant" --file "source-archive=$ASSISTANT_CURL_SOURCE" \
  --value "airplay-sysroot=$AIRPLAY_SYSROOT_KEY" --file "cross-gcc=${UI_CROSS}gcc" \
  --file "cross-strip=${UI_CROSS}strip")"
assistant_curl_status=rebuilt
rm -rf "$ASSISTANT_CURL_STAGE" "$RUN/components/assistant-curl"
if ! component_cache_restore assistant-curl "$assistant_curl_cache_key" "$ASSISTANT_CURL_STAGE"; then
  mkdir -p "$ASSISTANT_CURL_STAGE"
  JOBS="$JOBS" LIBREECHO_ASSISTANT_CROSS="$UI_CROSS" \
    LIBREECHO_ASSISTANT_RELINK_OUTPUT="$ASSISTANT_CURL_STAGE/relink" \
    "$ASSISTANT_CURL_BUILDER" "$ASSISTANT_CURL_SOURCE" \
    "$AIRPLAY_SYSROOT" "$ASSISTANT_CURL_STAGE/libreecho-curl" \
    "$ASSISTANT_CURL_STAGE/curl-COPYING" \
    | tee "$RUN/assistant-curl-build.log"
  require_relink_tree "$ASSISTANT_CURL_STAGE/relink" "assistant curl"
  component_cache_store assistant-curl "$assistant_curl_cache_key" "$ASSISTANT_CURL_STAGE"
else
  assistant_curl_status=hit
  printf 'component_cache_hit=assistant-curl\n' >"$RUN/assistant-curl-build.log"
fi
component_materialize assistant-curl "$assistant_curl_cache_key" "$assistant_curl_status" \
  "$ASSISTANT_CURL_STAGE" "$RUN/components/assistant-curl"
rm -rf "$ASSISTANT_CURL_STAGE"
ASSISTANT_CURL="$RUN/components/assistant-curl/libreecho-curl"
ASSISTANT_CURL_LICENSE="$RUN/components/assistant-curl/curl-COPYING"
[[ -f "$ASSISTANT_CURL" && -f "$ASSISTANT_CURL_LICENSE" &&
   -d "$RUN/components/assistant-curl/relink" ]] || {
  echo "ERROR: assistant HTTPS runtime build is incomplete" >&2
  exit 1
}
require_relink_tree "$RUN/components/assistant-curl/relink" "assistant curl"
fi

echo "=== building static ARM32 audio probe ==="
env LD_LIBRARY_PATH="$OTA_MUSL_NATIVE_ROOT/usr/lib:$OTA_MUSL_NATIVE_ROOT/lib" \
  "$AUDIO_CC" --sysroot="$OTA_MUSL_SYSROOT" \
  -static -no-pie -Os -Wall -Wextra -Werror -Wno-cpp \
  -I"$ADBD_KERNEL_HEADERS" \
  -ffile-prefix-map="$TOOLING_SRC"=/usr/src/LibreEcho-Platform \
  -fdebug-prefix-map="$TOOLING_SRC"=/usr/src/LibreEcho-Platform \
  -fmacro-prefix-map="$TOOLING_SRC"=/usr/src/LibreEcho-Platform \
  -Wl,--build-id=none \
  -o "$RUN/audio_probe" "$TOOLS_DIR/audio_probe.c"
audio_probe_sha="$(sha256sum "$RUN/audio_probe" | awk '{print $1}')"
echo "audio_probe_sha256=$audio_probe_sha"
cp -- "$AUDIO_TOOLS_DIR/tinyplay" "$RUN/tinyplay"
cp -- "$AUDIO_TOOLS_DIR/tinycap" "$RUN/tinycap"
cp -- "$AUDIO_TOOLS_DIR/tinymix" "$RUN/tinymix"
tinyplay_sha="$(sha256sum "$RUN/tinyplay" | awk '{print $1}')"
tinycap_sha="$(sha256sum "$RUN/tinycap" | awk '{print $1}')"
tinymix_sha="$(sha256sum "$RUN/tinymix" | awk '{print $1}')"
echo "tinyplay_sha256=$tinyplay_sha"
echo "tinycap_sha256=$tinycap_sha"
echo "tinymix_sha256=$tinymix_sha"

echo "=== rebuilding or restoring static ARM32 wireless-tools iwconfig ==="
[[ -x "$NETWORK_TOOLS_BUILDER" ]] || {
  echo "ERROR: network tools builder is missing or not executable: $NETWORK_TOOLS_BUILDER" >&2
  exit 1
}
wireless_tools_cache_key="$(component_cache_key wireless-tools \
  --tree "platform-network-tools=$TOOLS_DIR/network-tools" --tree "linux-uapi=$ADBD_KERNEL_HEADERS" \
  --value "toolchain=$CORE_TOOLCHAIN_KEY" --file "source-archive=$WIRELESS_TOOLS_SOURCE_ARCHIVE")"
wireless_tools_status=rebuilt
if ! component_cache_restore wireless-tools "$wireless_tools_cache_key" "$WIRELESS_TOOLS_OUTPUT"; then
  "$NETWORK_TOOLS_BUILDER" \
    --archive "$WIRELESS_TOOLS_SOURCE_ARCHIVE" \
    --output "$WIRELESS_TOOLS_OUTPUT" \
    --cc "${MUSL_CROSS_PREFIX}gcc" \
    --ar "${MUSL_CROSS_PREFIX}ar" \
    --ranlib "${MUSL_CROSS_PREFIX}ranlib" \
    --sysroot "$OTA_MUSL_SYSROOT" \
    --native-root "$OTA_MUSL_NATIVE_ROOT" \
    --kernel-headers "$ADBD_KERNEL_HEADERS" | tee "$RUN/wireless-tools-build.log"
  component_cache_store wireless-tools "$wireless_tools_cache_key" "$WIRELESS_TOOLS_OUTPUT"
else
  wireless_tools_status=hit
  printf 'component_cache_hit=wireless-tools\n' >"$RUN/wireless-tools-build.log"
fi
component_materialize wireless-tools "$wireless_tools_cache_key" "$wireless_tools_status" "$WIRELESS_TOOLS_OUTPUT" "$RUN/components/wireless-tools"
WIRELESS_TOOLS_OUTPUT="$RUN/components/wireless-tools"
install -m 0644 "$WIRELESS_TOOLS_OUTPUT/wireless-tools-source.json" \
  "$RUN/wireless-tools-source.json"
install -m 0644 "$WIRELESS_TOOLS_OUTPUT/wireless-tools-COPYING" \
  "$RUN/wireless-tools-COPYING"
IWCONFIG_OUTPUT="$WIRELESS_TOOLS_OUTPUT/iwconfig"
[[ -f "$IWCONFIG_OUTPUT" && ! -L "$IWCONFIG_OUTPUT" ]] || {
  echo "ERROR: network tools builder did not produce iwconfig" >&2
  exit 1
}
cp -- "$IWCONFIG_OUTPUT" "$RUN/iwconfig"
iwconfig_sha="$(sha256sum "$RUN/iwconfig" | awk '{print $1}')"
echo "iwconfig_sha256=$iwconfig_sha"

echo "=== rebuilding or restoring source-locked wireless regulatory database ==="
REGDB_BUILDER="$TOOLS_DIR/network-tools/wireless-regdb/build_wireless_regdb.sh"
[[ -x "$REGDB_BUILDER" ]] || { echo "ERROR: wireless-regdb builder is missing or not executable" >&2; exit 1; }
wireless_regdb_cache_key="$(component_cache_key wireless-regdb \
  --file "source-archive=$WIRELESS_REGDB_SOURCE_ARCHIVE" --file "builder=$REGDB_BUILDER")"
wireless_regdb_status=rebuilt
if ! component_cache_restore wireless-regdb "$wireless_regdb_cache_key" "$WIRELESS_REGDB_OUTPUT"; then
  "$REGDB_BUILDER" --archive "$WIRELESS_REGDB_SOURCE_ARCHIVE" --output "$WIRELESS_REGDB_OUTPUT" | tee "$RUN/wireless-regdb-build.log"
  component_cache_store wireless-regdb "$wireless_regdb_cache_key" "$WIRELESS_REGDB_OUTPUT"
else
  wireless_regdb_status=hit
  printf 'component_cache_hit=wireless-regdb\n' >"$RUN/wireless-regdb-build.log"
fi
component_materialize wireless-regdb "$wireless_regdb_cache_key" "$wireless_regdb_status" "$WIRELESS_REGDB_OUTPUT" "$RUN/components/wireless-regdb"
WIRELESS_REGDB_OUTPUT="$RUN/components/wireless-regdb"
install -m 0644 "$WIRELESS_REGDB_OUTPUT/wireless-regdb-source.json" \
  "$RUN/wireless-regdb-source.json"
for regdb_name in regulatory.db regulatory.db.p7s; do
  generated="$WIRELESS_REGDB_OUTPUT/$regdb_name"
  overlay="$TOOLS_DIR/initramfs/$regdb_name"
  [[ -f "$generated" && ! -L "$generated" && -f "$overlay" && ! -L "$overlay" ]] || {
    echo "ERROR: wireless-regdb materialization is incomplete: $regdb_name" >&2; exit 1
  }
  [[ "$(sha256sum "$generated" | awk '{print $1}')" == "$(sha256sum "$overlay" | awk '{print $1}')" ]] || {
    echo "ERROR: wireless-regdb materialization differs from the image overlay: $regdb_name" >&2; exit 1
  }
  cp -- "$generated" "$RUN/$regdb_name"
done

AIRPLAY_PAYLOAD=
AIRPLAY_FEATURE_MANIFEST=
airplay_payload_sha=
airplay_payload_size=
airplay_feature_manifest_sha=
airplay_audio_contract_sha=
TTS_PAYLOAD=
TTS_FEATURE_MANIFEST=
tts_payload_sha=
tts_payload_size=
tts_feature_manifest_sha=
WAKE_PAYLOAD=
WAKE_FEATURE_MANIFEST=
wake_payload_sha=
wake_payload_size=
wake_feature_manifest_sha=
STT_PAYLOAD=
STT_FEATURE_MANIFEST=
stt_payload_sha=
stt_payload_size=
stt_feature_manifest_sha=
ASSISTANT_PAYLOAD=
ASSISTANT_FEATURE_MANIFEST=
assistant_payload_sha=
assistant_payload_size=
assistant_feature_manifest_sha=
feature_builder_args=()
feature_verifier_args=()
if [[ "$FEATURES_ENABLED" == 1 ]]; then
echo "=== validating immutable Radar-Puffin speaker transport contract ==="
AIRPLAY_AUDIO_CONTRACT="$TOOLS_DIR/airplay/test_audio_engine_contract.py"
[[ -f "$AIRPLAY_AUDIO_CONTRACT" && ! -L "$AIRPLAY_AUDIO_CONTRACT" ]] || {
  echo "ERROR: AirPlay audio transport contract is missing: $AIRPLAY_AUDIO_CONTRACT" >&2
  exit 1
}
python3 -B "$AIRPLAY_AUDIO_CONTRACT" | tee "$RUN/airplay-audio-contract.log"
airplay_audio_contract_sha="$(sha256sum "$RUN/airplay-audio-contract.log" | awk '{print $1}')"

echo "=== building packaged ARM32 AirPlay 2 payload ==="
AIRPLAY_BUILDER="$TOOLS_DIR/airplay/build_airplay.sh"
[[ -x "$AIRPLAY_BUILDER" ]] || {
  echo "ERROR: AirPlay builder is missing or not executable: $AIRPLAY_BUILDER" >&2
  exit 1
}
[[ -d "$AIRPLAY_SYSROOT" ]] || {
  echo "ERROR: missing pinned ARMHF AirPlay dependency sysroot: $AIRPLAY_SYSROOT" >&2
  echo "       Set LIBREECHO_AIRPLAY_SYSROOT to the reviewed sysroot containing Avahi, ALSA, OpenSSL, libplist, libsodium, libgcrypt, UUID and the glibc runtime closure." >&2
  exit 1
}
[[ -x "$AIRPLAY_CXX" ]] || {
  echo "ERROR: ARMHF C++ compiler not found: $AIRPLAY_CXX" >&2
  exit 1
}
# The AirPlay builder derives CC/AR from CROSS_PREFIX (default
# /usr/bin/arm-linux-gnueabihf-, absent on the hosted runner).  Pin it to the
# same ARMHF glibc cross used for the UI daemons so nqptp/shairport/tinyalsa
# compile with the staged compiler instead of a missing system path.
airplay_build_env=("CXX=$AIRPLAY_CXX" "CROSS_PREFIX=$UI_CROSS")
if [[ -n "$AIRPLAY_COMPILER_PATH" ]]; then
  airplay_build_env+=("COMPILER_PATH=$AIRPLAY_COMPILER_PATH")
fi
if [[ -n "$AIRPLAY_HOST_BIN" ]]; then
  airplay_build_env+=("PATH=$AIRPLAY_HOST_BIN:$PATH")
fi
airplay_build_env+=("LD_LIBRARY_PATH=$AIRPLAY_HOST_LIB${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}")
airplay_build_env+=("LIBREECHO_AIRPLAY_ALSA_DATA=$AIRPLAY_ALSA_DATA")
# Lidar compiles the shared engine with its own product code enabled.  The
# variant names its stage and cache entry apart; radar and biscuit keep the
# previous environment, commands and paths.
AIRPLAY_VARIANT=
AIRPLAY_VARIANT_KEY_ARGS=()
if [[ "$TARGET" == lidar ]]; then
  AIRPLAY_VARIANT=-lidar
  airplay_build_env+=("LIBREECHO_AUDIO_ENGINE_CFLAGS=-DLIBREECHO_TARGET_LIDAR")
  AIRPLAY_VARIANT_KEY_ARGS=(--value "target=lidar")
fi

# The 3.18 TinyALSA build needs the legacy kernel UAPI.  In 6.1,
# include/linux/compiler_types.h makes that injection collide with the
# userspace __user compatibility macro in the pinned TinyALSA sources; the
# cross-toolchain headers are the correct userspace interface there.
if [[ ! -f "$KERNEL_SRC/include/linux/compiler_types.h" ]]; then
  airplay_build_env+=("LIBREECHO_AIRPLAY_KERNEL_HEADERS=$KERNEL_SRC")
fi
# AirPlay is cached as a complete, symlink-free builder output.  The key
# includes the Platform AirPlay subtree, all pinned archives, the target sysroot,
# host plistutil, compiler, and ALSA data, so a changed AirPlay fix invalidates
# only AirPlay rather than every core component.
airplay_cache_key_args=(
  --value "payload_layout=v2" \
  --tree "platform-airplay=$TOOLS_DIR/airplay" \
  --value "airplay-sysroot=$AIRPLAY_SYSROOT_KEY" --tree "alsa-data=$AIRPLAY_ALSA_DATA" \
  --file "nqptp-source=$INPUTS/nqptp-1.2.9.tar.gz" \
  --file "shairport-source=$INPUTS/shairport-sync-5.6.2.tar.gz" \
  --file "ffmpeg-source=$INPUTS/ffmpeg-6.1.6.tar.xz" \
  --file "tinyalsa-source=$AIRPLAY_TINYALSA_ARCHIVE" \
  --file "airplay-cxx=$AIRPLAY_CXX" --file "host-plistutil=$AIRPLAY_PLISTUTIL" \
  --tree "host-lib=$AIRPLAY_HOST_LIB" \
  --value "compiler_path_configured=${AIRPLAY_COMPILER_PATH:+1}"
)
if [[ -n "$AIRPLAY_HOST_BIN" ]]; then
  airplay_cache_key_args+=(--tree "host-bin=$AIRPLAY_HOST_BIN")
fi
if [[ -n "$AIRPLAY_COMPILER_PATH" ]]; then
  IFS=: read -r -a airplay_compiler_paths <<<"$AIRPLAY_COMPILER_PATH"
  for index in "${!airplay_compiler_paths[@]}"; do
    compiler_path=${airplay_compiler_paths[$index]}
    [[ -d "$compiler_path" && ! -L "$compiler_path" ]] || {
      echo "ERROR: unsafe AirPlay COMPILER_PATH entry: $compiler_path" >&2
      exit 1
    }
    airplay_cache_key_args+=(--tree "compiler-path-$index=$compiler_path")
  done
fi
if [[ ! -f "$KERNEL_SRC/include/linux/compiler_types.h" ]]; then
  airplay_cache_key_args+=(--tree "airplay-kernel-headers=$KERNEL_SRC")
else
  airplay_cache_key_args+=(--value "airplay_kernel_headers=toolchain-userspace")
fi
airplay_cache_key="$(component_cache_key airplay "${airplay_cache_key_args[@]}" \
  "${AIRPLAY_VARIANT_KEY_ARGS[@]}")"
AIRPLAY_STAGE="$RUN/airplay-stage$AIRPLAY_VARIANT"
airplay_status=rebuilt
rm -rf "$AIRPLAY_STAGE" "$RUN/components/airplay$AIRPLAY_VARIANT"
# The cache payload carries both the builder output and the relink object
# tree.  On a cache hit the builder never runs, so the relink objects needed
# by the corresponding-source offer must come from the same verified payload.
if ! component_cache_restore airplay "$airplay_cache_key" "$AIRPLAY_STAGE"; then
  mkdir -p "$AIRPLAY_STAGE"
  env "${airplay_build_env[@]}" \
    "LIBREECHO_AIRPLAY_RELINK_OUTPUT=$AIRPLAY_STAGE/airplay-relink" \
    "$AIRPLAY_BUILDER" \
    "$INPUTS/nqptp-1.2.9.tar.gz" \
    "$INPUTS/shairport-sync-5.6.2.tar.gz" \
    "$INPUTS/ffmpeg-6.1.6.tar.xz" \
    "$AIRPLAY_TINYALSA_ARCHIVE" \
    "$AIRPLAY_SYSROOT" "$AIRPLAY_STAGE/airplay" | tee "$RUN/airplay-build.log"
  require_relink_tree "$AIRPLAY_STAGE/airplay-relink" "AirPlay"
  component_cache_store airplay "$airplay_cache_key" "$AIRPLAY_STAGE"
else
  airplay_status=hit
  printf 'component_cache_hit=airplay\n' >"$RUN/airplay-build.log"
fi
[[ -d "$AIRPLAY_STAGE/airplay" && -d "$AIRPLAY_STAGE/airplay-relink" ]] || {
  echo "ERROR: AirPlay cache payload is incomplete (airplay or airplay-relink missing)" >&2
  exit 1
}
require_relink_tree "$AIRPLAY_STAGE/airplay-relink" "AirPlay"
component_materialize airplay "$airplay_cache_key" "$airplay_status" \
  "$AIRPLAY_STAGE" "$RUN/components/airplay$AIRPLAY_VARIANT"
rm -rf "$AIRPLAY_STAGE"
AIRPLAY_OUTPUT="$RUN/components/airplay$AIRPLAY_VARIANT/airplay"
[[ -f "$AIRPLAY_OUTPUT/nqptp" && -f "$AIRPLAY_OUTPUT/shairport-sync" && \
   -f "$AIRPLAY_OUTPUT/avahi-daemon" && -f "$AIRPLAY_OUTPUT/dbus-daemon" && \
   -f "$AIRPLAY_OUTPUT/libreecho-airplay-audio" && \
   -f "$AIRPLAY_OUTPUT/libreecho-audio-engine" && \
   -d "$AIRPLAY_OUTPUT/runtime" ]] || {
  echo "ERROR: AirPlay builder did not produce the complete payload" >&2
  exit 1
}
nqptp_sha="$(sha256sum "$AIRPLAY_OUTPUT/nqptp" | awk '{print $1}')"
shairport_sync_sha="$(sha256sum "$AIRPLAY_OUTPUT/shairport-sync" | awk '{print $1}')"
avahi_daemon_sha="$(sha256sum "$AIRPLAY_OUTPUT/avahi-daemon" | awk '{print $1}')"
dbus_daemon_sha="$(sha256sum "$AIRPLAY_OUTPUT/dbus-daemon" | awk '{print $1}')"
audio_producer_sha="$(sha256sum "$AIRPLAY_OUTPUT/libreecho-airplay-audio" | awk '{print $1}')"
audio_engine_sha="$(sha256sum "$AIRPLAY_OUTPUT/libreecho-audio-engine" | awk '{print $1}')"
echo "nqptp_sha256=$nqptp_sha"
echo "shairport_sync_sha256=$shairport_sync_sha"
echo "avahi_daemon_sha256=$avahi_daemon_sha"
echo "dbus_daemon_sha256=$dbus_daemon_sha"
echo "audio_producer_sha256=$audio_producer_sha"
echo "audio_engine_sha256=$audio_engine_sha"

echo "=== building the static ARM32 Sendspin player for the AirPlay 2 payload ==="
# The pinned Sendspin sources arrive with the public inputs (archive hashes
# verified, declared patches applied). Release builds must ship the player; a
# private build without those inputs packages AirPlay 2 without it, which the
# device reports as Sendspin unavailable.
SENDSPIN_BUILDER="$TOOLS_DIR/sendspin/build_sendspind.sh"
SENDSPIN_OUTPUT=
if [[ -d "$INPUTS/sendspin-sdk" ]]; then
  [[ -x "$SENDSPIN_BUILDER" ]] || {
    echo "ERROR: Sendspin player builder is missing or not executable: $SENDSPIN_BUILDER" >&2
    exit 1
  }
  SENDSPIN_OUTPUT="$RUN/components/sendspin"
  rm -rf "$SENDSPIN_OUTPUT"
  CROSS_PREFIX="$UI_CROSS" "$SENDSPIN_BUILDER" "$UI_SOURCE" "$INPUTS" "$SENDSPIN_OUTPUT" \
    | tee "$RUN/sendspin-player-build.log"
  sendspind_sha="$(sha256sum "$SENDSPIN_OUTPUT/libreecho-sendspind" | awk '{print $1}')"
  echo "sendspind_sha256=$sendspind_sha"
elif [[ "$PUBLIC_RELEASE_MODE" == 1 ]]; then
  echo "ERROR: release build lacks the pinned Sendspin sources under $INPUTS" >&2
  exit 1
else
  echo "WARNING: no Sendspin sources under $INPUTS; AirPlay 2 is packaged without the Sendspin player" >&2
fi

echo "=== packaging AirPlay 2 as an external feature payload ==="
AIRPLAY_FEATURE_PACKAGER="$TOOLS_DIR/airplay/package_feature.sh"
[[ -x "$AIRPLAY_FEATURE_PACKAGER" ]] || {
  echo "ERROR: AirPlay feature packager is missing or not executable: $AIRPLAY_FEATURE_PACKAGER" >&2
  exit 1
}
AIRPLAY_PAYLOAD="$RUN/features/airplay2.squashfs"
AIRPLAY_FEATURE_MANIFEST="$RUN/features/airplay2.manifest.json"
mkdir -p "$RUN/features"
if [[ -n "$AIRPLAY_PAYLOAD_OVERRIDE" || -n "$AIRPLAY_MANIFEST_OVERRIDE" ]]; then
  adopt_feature_payload airplay2 "$AIRPLAY_PAYLOAD_OVERRIDE" "$AIRPLAY_MANIFEST_OVERRIDE" \
    "$AIRPLAY_PAYLOAD" "$AIRPLAY_FEATURE_MANIFEST" | tee "$RUN/airplay-feature-build.log"
else
  LIBREECHO_AIRPLAY_SENDSPIN="$SENDSPIN_OUTPUT" \
    "$AIRPLAY_FEATURE_PACKAGER" "$AIRPLAY_OUTPUT" "$UI_BUNDLE" \
    "$AIRPLAY_PAYLOAD" "$AIRPLAY_FEATURE_MANIFEST" | tee "$RUN/airplay-feature-build.log"
fi
[[ -f "$AIRPLAY_PAYLOAD" && -f "$AIRPLAY_FEATURE_MANIFEST" ]] || {
  echo "ERROR: AirPlay feature payload package is incomplete" >&2
  exit 1
}
airplay_payload_sha="$(sha256sum "$AIRPLAY_PAYLOAD" | awk '{print $1}')"
airplay_payload_size="$(stat -c %s "$AIRPLAY_PAYLOAD")"
airplay_feature_manifest_sha="$(sha256sum "$AIRPLAY_FEATURE_MANIFEST" | awk '{print $1}')"
echo "airplay_payload_sha256=$airplay_payload_sha"
echo "airplay_payload_size=$airplay_payload_size"
echo "airplay_feature_manifest_sha256=$airplay_feature_manifest_sha"

echo "=== packaging two-voice TTS as an external feature payload ==="
TTS_FEATURE_PACKAGER="$TOOLS_DIR/tts/package_feature.sh"
[[ -x "$TTS_FEATURE_PACKAGER" ]] || {
  echo "ERROR: TTS feature packager is missing or not executable: $TTS_FEATURE_PACKAGER" >&2
  exit 1
}
TTS_PAYLOAD="$RUN/features/tts.squashfs"
TTS_FEATURE_MANIFEST="$RUN/features/tts.manifest.json"
if [[ -n "$TTS_PAYLOAD_OVERRIDE" || -n "$TTS_MANIFEST_OVERRIDE" ]]; then
  adopt_feature_payload tts "$TTS_PAYLOAD_OVERRIDE" "$TTS_MANIFEST_OVERRIDE" \
    "$TTS_PAYLOAD" "$TTS_FEATURE_MANIFEST" | tee "$RUN/tts-feature-build.log"
else
  "$TTS_FEATURE_PACKAGER" "$TTS_DAEMON" "$TTS_NORTHERN_MALE_MODEL" \
    "$TTS_FEMALE_MODEL" "$TTS_TOKENS" "$TTS_ESPEAK_DATA" \
    "$TTS_PAYLOAD" "$TTS_FEATURE_MANIFEST" | tee "$RUN/tts-feature-build.log"
fi
[[ -f "$TTS_PAYLOAD" && -f "$TTS_FEATURE_MANIFEST" ]] || {
  echo "ERROR: TTS feature payload package is incomplete" >&2
  exit 1
}
tts_payload_sha="$(sha256sum "$TTS_PAYLOAD" | awk '{print $1}')"
tts_payload_size="$(stat -c %s "$TTS_PAYLOAD")"
tts_feature_manifest_sha="$(sha256sum "$TTS_FEATURE_MANIFEST" | awk '{print $1}')"
echo "tts_payload_sha256=$tts_payload_sha"
echo "tts_payload_size=$tts_payload_size"
echo "tts_feature_manifest_sha256=$tts_feature_manifest_sha"

if [[ "$WAKEWORD_ENABLED" == 1 ]]; then
  echo "=== packaging dual-engine wakeword as an external feature payload ==="
WAKE_FEATURE_PACKAGER="$TOOLS_DIR/wakeword/package_feature.sh"
[[ -x "$WAKE_FEATURE_PACKAGER" ]] || {
  echo "ERROR: wakeword feature packager is missing: $WAKE_FEATURE_PACKAGER" >&2
  exit 1
}
WAKE_PAYLOAD="$RUN/features/wakeword.squashfs"
WAKE_FEATURE_MANIFEST="$RUN/features/wakeword.manifest.json"
if [[ -n "$WAKEWORD_PAYLOAD_OVERRIDE" || -n "$WAKEWORD_MANIFEST_OVERRIDE" ]]; then
  adopt_feature_payload wakeword "$WAKEWORD_PAYLOAD_OVERRIDE" "$WAKEWORD_MANIFEST_OVERRIDE" \
    "$WAKE_PAYLOAD" "$WAKE_FEATURE_MANIFEST" | tee "$RUN/wakeword-feature-build.log"
else
  LIBREECHO_WAKE_MWW_PREFIX="$WAKE_TFLM_PREFIX" \
  LIBREECHO_MWW_MODELS="$WAKE_MWW_MODELS" \
    "$WAKE_FEATURE_PACKAGER" "$WAKE_DAEMON" "$WAKE_MEL_MODEL" \
    "$WAKE_EMBEDDING_MODEL" "$WAKE_CLASSIFIER_MODEL" \
    "$WAKE_PAYLOAD" "$WAKE_FEATURE_MANIFEST" | tee "$RUN/wakeword-feature-build.log"
fi
[[ -f "$WAKE_PAYLOAD" && -f "$WAKE_FEATURE_MANIFEST" ]] || {
  echo "ERROR: wakeword feature payload package is incomplete" >&2
  exit 1
}
wake_payload_sha="$(sha256sum "$WAKE_PAYLOAD" | awk '{print $1}')"
wake_payload_size="$(stat -c %s "$WAKE_PAYLOAD")"
wake_feature_manifest_sha="$(sha256sum "$WAKE_FEATURE_MANIFEST" | awk '{print $1}')"
echo "wakeword_payload_sha256=$wake_payload_sha"
echo "wakeword_payload_size=$wake_payload_size"
echo "wakeword_feature_manifest_sha256=$wake_feature_manifest_sha"
fi

echo "=== packaging English streaming STT as an external feature payload ==="
STT_FEATURE_PACKAGER="$TOOLS_DIR/stt/package_feature.sh"
[[ -x "$STT_FEATURE_PACKAGER" ]] || {
  echo "ERROR: STT feature packager is missing: $STT_FEATURE_PACKAGER" >&2
  exit 1
}
STT_PAYLOAD="$RUN/features/stt.squashfs"
STT_FEATURE_MANIFEST="$RUN/features/stt.manifest.json"
if [[ -n "$STT_PAYLOAD_OVERRIDE" || -n "$STT_MANIFEST_OVERRIDE" ]]; then
  adopt_feature_payload stt "$STT_PAYLOAD_OVERRIDE" "$STT_MANIFEST_OVERRIDE" \
    "$STT_PAYLOAD" "$STT_FEATURE_MANIFEST" | tee "$RUN/stt-feature-build.log"
else
  "$STT_FEATURE_PACKAGER" "$STT_DAEMON" "$STT_ENCODER" "$STT_DECODER" \
    "$STT_JOINER" "$STT_TOKENS" "$STT_MODEL_LICENSE" \
    "$STT_PAYLOAD" "$STT_FEATURE_MANIFEST" | tee "$RUN/stt-feature-build.log"
fi
[[ -f "$STT_PAYLOAD" && -f "$STT_FEATURE_MANIFEST" ]] || {
  echo "ERROR: STT feature payload package is incomplete" >&2
  exit 1
}
# Public inputs pin the upstream graph. Platform masks missing history at
# package time. Verify the delivered graph even when adopting a cached payload.
stt_decoder_expected=c03d093958235e695c65ca330f45567cd927ba224df11857f93e996be9cea291
stt_decoder_path=usr/local/share/libreecho/stt/decoder-epoch-99-avg-1.int8.onnx
stt_decoder_actual="$(unsquashfs -processors 1 -cat "$STT_PAYLOAD" "$stt_decoder_path" | sha256sum | cut -d' ' -f1)"
if [[ "$stt_decoder_actual" != "$stt_decoder_expected" ]]; then
  echo "ERROR: packaged STT decoder does not match the corrected Zipformer graph" >&2
  exit 1
fi
echo "stt_decoder_sha256=$stt_decoder_actual"
stt_payload_sha="$(sha256sum "$STT_PAYLOAD" | awk '{print $1}')"
stt_payload_size="$(stat -c %s "$STT_PAYLOAD")"
stt_feature_manifest_sha="$(sha256sum "$STT_FEATURE_MANIFEST" | awk '{print $1}')"
echo "stt_payload_sha256=$stt_payload_sha"
echo "stt_payload_size=$stt_payload_size"
echo "stt_feature_manifest_sha256=$stt_feature_manifest_sha"

echo "=== packaging streamed assistant as an external feature payload ==="
ASSISTANT_FEATURE_PACKAGER="$TOOLS_DIR/assistant/package_feature.sh"
[[ -x "$ASSISTANT_FEATURE_PACKAGER" ]] || {
  echo "ERROR: assistant feature packager is missing: $ASSISTANT_FEATURE_PACKAGER" >&2
  exit 1
}
ASSISTANT_PAYLOAD="$RUN/features/assistant.squashfs"
ASSISTANT_FEATURE_MANIFEST="$RUN/features/assistant.manifest.json"
if [[ -n "$ASSISTANT_PAYLOAD_OVERRIDE" || -n "$ASSISTANT_MANIFEST_OVERRIDE" ]]; then
  adopt_feature_payload assistant "$ASSISTANT_PAYLOAD_OVERRIDE" "$ASSISTANT_MANIFEST_OVERRIDE" \
    "$ASSISTANT_PAYLOAD" "$ASSISTANT_FEATURE_MANIFEST" | tee "$RUN/assistant-feature-build.log"
else
  "$ASSISTANT_FEATURE_PACKAGER" "$AGENT_DAEMON" "$ASSISTANT_CURL" \
    "$ASSISTANT_CA_BUNDLE" "$ASSISTANT_CURL_LICENSE" \
    "$ASSISTANT_CA_COPYRIGHT" "$ASSISTANT_PAYLOAD" \
    "$ASSISTANT_FEATURE_MANIFEST" | tee "$RUN/assistant-feature-build.log"
fi
[[ -f "$ASSISTANT_PAYLOAD" && -f "$ASSISTANT_FEATURE_MANIFEST" ]] || {
  echo "ERROR: assistant feature payload package is incomplete" >&2
  exit 1
}
assistant_payload_sha="$(sha256sum "$ASSISTANT_PAYLOAD" | awk '{print $1}')"
assistant_payload_size="$(stat -c %s "$ASSISTANT_PAYLOAD")"
assistant_feature_manifest_sha="$(
  sha256sum "$ASSISTANT_FEATURE_MANIFEST" | awk '{print $1}'
)"
echo "assistant_payload_sha256=$assistant_payload_sha"
echo "assistant_payload_size=$assistant_payload_size"
echo "assistant_feature_manifest_sha256=$assistant_feature_manifest_sha"
feature_builder_args=(
  --airplay-payload "$AIRPLAY_PAYLOAD"
  --airplay-payload-manifest "$AIRPLAY_FEATURE_MANIFEST"
  --tts-payload "$TTS_PAYLOAD"
  --tts-payload-manifest "$TTS_FEATURE_MANIFEST"
  --stt-payload "$STT_PAYLOAD"
  --stt-payload-manifest "$STT_FEATURE_MANIFEST"
  --assistant-payload "$ASSISTANT_PAYLOAD"
  --assistant-payload-manifest "$ASSISTANT_FEATURE_MANIFEST"
)
feature_verifier_args=(
  --expected-airplay-payload-sha256 "$airplay_payload_sha"
  --expected-airplay-payload-size "$airplay_payload_size"
  --expected-tts-payload-sha256 "$tts_payload_sha"
  --expected-tts-payload-size "$tts_payload_size"
  --expected-stt-payload-sha256 "$stt_payload_sha"
  --expected-stt-payload-size "$stt_payload_size"
  --expected-assistant-payload-sha256 "$assistant_payload_sha"
  --expected-assistant-payload-size "$assistant_payload_size"
)
if [[ "$WAKEWORD_ENABLED" == 1 ]]; then
  feature_builder_args+=(
    --wakeword-payload "$WAKE_PAYLOAD"
    --wakeword-payload-manifest "$WAKE_FEATURE_MANIFEST"
  )
  feature_verifier_args+=(
    --expected-wakeword-payload-sha256 "$wake_payload_sha"
    --expected-wakeword-payload-size "$wake_payload_size"
  )
fi
fi

# The Smart Home Hub rides with the OTA image only: the diagnostic image has no
# responder to register with.  lidar-efr32 (Off and Zigbee) is always built;
# the Thread runtime is added only when the OpenThread inputs are supplied.
LIDAR_EFR32_BINARY=
lidar_efr32_sha=
OTBR_AGENT=
otbr_agent_sha=
lidar_thread_builder_args=()
if [[ "$KERNEL_ARCH" == arm64 && "$IMAGE_PROFILE" == ota ]]; then
  echo "=== building static ARM32 EFR32 radio tool ==="
  "${UI_CROSS}gcc" -O2 -Wall -Wextra -Werror -static \
    -o "$RUN/lidar-efr32" "$LIDAR_EFR32_SOURCE" 2>&1 | tee "$RUN/lidar-efr32-build.log"
  LIDAR_EFR32_BINARY="$RUN/lidar-efr32"
  lidar_efr32_sha="$(sha256sum "$LIDAR_EFR32_BINARY" | awk '{print $1}')"
  echo "lidar_efr32_sha256=$lidar_efr32_sha"
  lidar_thread_builder_args=(--lidar-efr32 "$LIDAR_EFR32_BINARY")

  if [[ -n "$OTBR_SOURCE" ]]; then
    echo "=== building the static ARM32 OpenThread border agent ==="
    OT_BR_SRC="$OTBR_SOURCE" OTBR_DEPS="$OTBR_DEPS" \
      ARM_CC="${UI_CROSS}gcc" ARM_CXX="${UI_CROSS}g++" JOBS="$JOBS" \
      "$OTBR_BUILDER" "$RUN/otbr-build" | tee "$RUN/otbr-build.log"
    OTBR_AGENT="$RUN/otbr-build/src/agent/otbr-agent"
    [[ -f "$OTBR_AGENT" && ! -L "$OTBR_AGENT" ]] || {
      echo "ERROR: OpenThread border agent was not built: $OTBR_AGENT" >&2
      exit 1
    }
    otbr_agent_sha="$(sha256sum "$OTBR_AGENT" | awk '{print $1}')"
    echo "otbr_agent_sha256=$otbr_agent_sha"
    lidar_thread_builder_args+=(--otbr-agent "$OTBR_AGENT")
  else
    echo "=== OpenThread inputs not supplied: Smart Home Hub built for Off and Zigbee only ==="
  fi
fi

ssh_builder_args=()
ssh_verifier_args=()
dropbear_sha=
dropbearkey_sha=
scp_sha=
if [[ "$SSH_ENABLED" == 1 ]]; then
  echo "=== building static ARM32 WebUI-account SSH server ==="
  DROPBEAR_BUILDER="$TOOLS_DIR/ssh/build_dropbear.sh"
  [[ -x "$DROPBEAR_BUILDER" ]] || {
    echo "ERROR: SSH builder is missing or not executable: $DROPBEAR_BUILDER" >&2
    exit 1
  }
  # The builder resolves its inputs and its ARM32 toolchain from defaults that do
  # not hold in a hosted build: inputs from LIBREECHO_PIPELINE_ROOT (nothing
  # populates $BUILD_ROOT/inputs) and the compiler from /usr/bin.  Both are
  # pointed at the pipeline's own locations here, and the builder still hashes
  # every input against its own pins.  The output root needs no override: both
  # sides already agree on $BUILD_ROOT/work/dropbear-2026.93.
  LIBREECHO_PIPELINE_ROOT="$BUILD_ROOT" \
    DROPBEAR_CROSS_PREFIX="$CROSS" \
    DROPBEAR_SOURCE_ARCHIVE="$INPUTS/dropbear-2026.93.tar.bz2" \
    DROPBEAR_LIBCRYPT_DEV_PACKAGE="$INPUTS/libcrypt-dev_4.4.36-4build1_armhf.deb" \
    DROPBEAR_LIBCRYPT_RUNTIME_PACKAGE="$INPUTS/libcrypt1_4.4.36-4build1_armhf.deb" \
    "$DROPBEAR_BUILDER" | tee "$RUN/dropbear-build.log"
  DROPBEAR_OUTPUT="$WORK_ROOT/dropbear-2026.93/output"
  [[ -f "$DROPBEAR_OUTPUT/dropbear" && -f "$DROPBEAR_OUTPUT/dropbearkey" &&
     -f "$DROPBEAR_OUTPUT/scp" ]] || {
    echo "ERROR: SSH builder did not produce dropbear, dropbearkey and scp" >&2
    exit 1
  }
  dropbear_sha="$(sha256sum "$DROPBEAR_OUTPUT/dropbear" | awk '{print $1}')"
  dropbearkey_sha="$(sha256sum "$DROPBEAR_OUTPUT/dropbearkey" | awk '{print $1}')"
  scp_sha="$(sha256sum "$DROPBEAR_OUTPUT/scp" | awk '{print $1}')"
  echo "dropbear_sha256=$dropbear_sha"
  echo "dropbearkey_sha256=$dropbearkey_sha"
  echo "scp_sha256=$scp_sha"
  ssh_builder_args=(
    --ssh-enabled
    --dropbear "$DROPBEAR_OUTPUT/dropbear"
    --dropbearkey "$DROPBEAR_OUTPUT/dropbearkey"
    --scp "$DROPBEAR_OUTPUT/scp"
  )
  ssh_verifier_args=(
    --expected-dropbear-sha256 "$dropbear_sha"
    --expected-dropbearkey-sha256 "$dropbearkey_sha"
    --expected-scp-sha256 "$scp_sha"
  )
fi

echo "=== checking kernel marker contract ==="
"$PIPELINE/check_marker_contract.sh" "$RUN/System.map" "$IMAGE_PROFILE" \
  "$KERNEL_SRC" "$TOOLING_SRC"

echo "=== verifying the shared mDNS discovery runtime contract ==="
# The shared discovery runtime is boot-contained and is not a feature payload:
# Home Assistant discovery must not acquire an AirPlay installation dependency.
# The hosted pipeline builds it from the exact package lock, verifies it with
# the Platform verifier, and records the corresponding-source/notice closure.
# Re-check the identity and the closure here, so a missing, swapped, or
# unverified runtime can never reach the recovery-image contract.
[[ -d "$MDNS_RUNTIME_ROOT" && ! -L "$MDNS_RUNTIME_ROOT" ]] || {
  echo "ERROR: shared mDNS runtime root is missing or unsafe: $MDNS_RUNTIME_ROOT" >&2
  exit 1
}
[[ -f "$MDNS_RUNTIME_ROOT/manifest.json" && ! -L "$MDNS_RUNTIME_ROOT/manifest.json" ]] || {
  echo "ERROR: shared mDNS runtime manifest is missing: $MDNS_RUNTIME_ROOT/manifest.json" >&2
  exit 1
}
mdns_runtime_manifest_sha="$(sha256sum "$MDNS_RUNTIME_ROOT/manifest.json" | awk '{print $1}')"
[[ "$mdns_runtime_manifest_sha" == "$MDNS_RUNTIME_MANIFEST_SHA256" ]] || {
  echo "ERROR: shared mDNS runtime manifest identity changed: $mdns_runtime_manifest_sha" >&2
  exit 1
}
MDNS_RUNTIME_VERIFIER="$TOOLS_DIR/mdns/verify_runtime.py"
[[ -f "$MDNS_RUNTIME_VERIFIER" && ! -L "$MDNS_RUNTIME_VERIFIER" ]] || {
  echo "ERROR: Platform shared mDNS runtime verifier is missing: $MDNS_RUNTIME_VERIFIER" >&2
  exit 1
}
python3 -B "$MDNS_RUNTIME_VERIFIER" \
  --runtime "$MDNS_RUNTIME_ROOT" \
  --manifest-sha256 "$MDNS_RUNTIME_MANIFEST_SHA256" | tee "$RUN/mdns-runtime-verify.log"
[[ -f "$MDNS_RUNTIME_SOURCE_MAP" && ! -L "$MDNS_RUNTIME_SOURCE_MAP" ]] || {
  echo "ERROR: shared mDNS runtime provenance record is missing: $MDNS_RUNTIME_SOURCE_MAP" >&2
  exit 1
}
python3 -B "$PIPELINE/ci/mdns_runtime.py" closure \
  --lock "$MDNS_RUNTIME_LOCK" \
  --runtime "$MDNS_RUNTIME_ROOT" \
  --source-offers "$MDNS_RUNTIME_SOURCE_OFFERS" \
  --manifest-sha256 "$MDNS_RUNTIME_MANIFEST_SHA256" \
  --output "$RUN/mdns-runtime-provenance.json" | tee "$RUN/mdns-runtime-contract.log"
mdns_runtime_source_map_sha="$(sha256sum "$MDNS_RUNTIME_SOURCE_MAP" | awk '{print $1}')"
mdns_runtime_provenance_sha="$(sha256sum "$RUN/mdns-runtime-provenance.json" | awk '{print $1}')"
[[ "$mdns_runtime_source_map_sha" == "$mdns_runtime_provenance_sha" ]] || {
  echo "ERROR: supplied shared mDNS runtime provenance disagrees with the rebuilt record" >&2
  exit 1
}
MDNS_RUNTIME_KEY="$("$PIPELINE/ci/mdns-runtime-key.sh" "$MDNS_RUNTIME_ROOT" "$TOOLS_DIR/mdns")"
record_component_identity mdns-runtime "$MDNS_RUNTIME_KEY"
# Pass the runtime output and its verified manifest/provenance identity into the
# recovery-image builder and the independent image verifier contract.
export LIBREECHO_MDNS_RUNTIME_ROOT="$MDNS_RUNTIME_ROOT"
export LIBREECHO_MDNS_RUNTIME_MANIFEST_SHA256="$MDNS_RUNTIME_MANIFEST_SHA256"
export LIBREECHO_MDNS_RUNTIME_SOURCE_MAP="$RUN/mdns-runtime-provenance.json"
echo "mdns_runtime_key=$MDNS_RUNTIME_KEY"
echo "mdns_runtime_manifest_sha256=$MDNS_RUNTIME_MANIFEST_SHA256"
echo "mdns_runtime_provenance_sha256=$mdns_runtime_provenance_sha"

# Snapshot the shared kernel/userspace/features ONCE before target packaging.
# Target-sensitive outputs never enter this shared snapshot.
SHARED_RUN="$RUN"
SHARED_RUN_ID="$run_id"
for package_target in "${selected_targets[@]}"; do
  if [[ "$package_target" != "${selected_targets[0]}" ]]; then
    cp -a -- "$SHARED_RUN" "$RUNS/${SHARED_RUN_ID}-$package_target"
  fi
done
package_target_image() (
TARGET=$1
# The legacy CURRENT is Radar-only; Biscuit never replaces Radar discovery.
[[ "$TARGET" == radar_puffin ]] || publish_current=0
export LIBREECHO_TARGET="$TARGET"
# Opt in only for the coordinated Radar PR or the 0.15.0 signed Radar
# sandbox. Published dev builds also use the dev channel and local signing.
export LIBREECHO_VOICE_FRONT_END=off
if [[ "$TARGET" == radar_puffin && "$UPDATE_CHANNEL" == dev &&
      "${GITHUB_EVENT_NAME:-}" == pull_request &&
      "${GITHUB_HEAD_REF:-}" == feature/voice456-all-product ]]; then
  export LIBREECHO_VOICE_FRONT_END=radar-v1
elif [[ "$TARGET" == radar_puffin && "$UPDATE_CHANNEL" == dev &&
        "${GITHUB_EVENT_NAME:-}" == workflow_dispatch &&
        "${GITHUB_REF:-}" == refs/heads/release/0.15.0 &&
        "${OTA_SIGNING_MODE:-}" == local ]]; then
  profile="$(python3 -I -B - "$GITHUB_EVENT_PATH" <<'PY'
import json, sys
with open(sys.argv[1], encoding="utf-8") as event:
    inputs = json.load(event)["inputs"]
required = {"build_purpose": "sandbox", "sandbox_signing": "signed",
            "targets": "radar_puffin", "ssh_enabled": "disabled"}
print("radar-v1" if required.items() <= inputs.items() else "off")
PY
)"
  export LIBREECHO_VOICE_FRONT_END="$profile"
fi
echo "voice_front_end=$LIBREECHO_VOICE_FRONT_END"
target_values="$(python3 -B "$PIPELINE/ci/validate-targets.py" --targets "$TARGET" --shell)"
eval "$target_values"
run_id="$SHARED_RUN_ID"
[[ "$TARGET" == "${selected_targets[0]}" ]] || run_id="$SHARED_RUN_ID-$TARGET"
RUN="$RUNS/$run_id"
COMPONENTS_MANIFEST="$RUN/components.json"
BUILDER="$IMAGE_TOOLS_DIR/build_recovery_image.py"
VERIFIER="$IMAGE_TOOLS_DIR/verify_recovery_image.py"
IMAGE_DTB="$RUN/$KERNEL_DTB_FILE"
IMAGE_DTB_SHA256="$dtbsha"
echo "radar_puffin_dtb_sha256=$IMAGE_DTB_SHA256"
BOOT_ENVELOPE="$RUN/boot-envelope.bin"
if [[ "$KERNEL_ARCH" == arm ]]; then
echo "=== packaging canonical ARM32 recovery image ==="
platform_args "$BOOT_ENVELOPE_GENERATOR"
python3 -B "$BOOT_ENVELOPE_GENERATOR" "${TARGET_TOOL_ARGS[@]}" --output "$BOOT_ENVELOPE" | tee "$RUN/boot-envelope-build.log"
platform_args "$BUILDER" --descriptor "$TARGET_DESCRIPTOR_SHA256"
# --zimage and the manifest's zimage key are the kept contract names for the
# kernel image slot; on arm64 they carry Image.
python3 -B "$BUILDER" "${TARGET_TOOL_ARGS[@]}" \
  --boot-envelope "$BOOT_ENVELOPE" \
  --adbd "$ADBD_BINARY" --adbd-source-metadata "$ADBD_METADATA" \
  --busybox "$BUSYBOX_OUTPUT/busybox" --expected-busybox-sha256 "$busybox_sha" \
  --musl-loader "$MUSL_LOADER" --expected-musl-loader-sha256 "$musl_loader_sha" \
  --image-profile "$IMAGE_PROFILE" --service-profile "$SERVICE_PROFILE" \
  --update-channel "$UPDATE_CHANNEL" \
  --feature-policy "$FEATURE_POLICY" \
  --bootctl "$OTA_BOOTCTL" \
  --update-verifier "$OTA_VERIFIER" --ota-public-key "$OTA_PUBLIC_KEY" \
  --audio-probe "$RUN/audio_probe" \
  --tinyplay "$RUN/tinyplay" --tinycap "$RUN/tinycap" --tinymix "$RUN/tinymix" \
  --iwconfig "$RUN/iwconfig" \
  --iwconfig-source-metadata "$RUN/wireless-tools-source.json" \
  --ui-bundle "$UI_BUNDLE" --mdns-runtime "$MDNS_RUNTIME_ROOT" --ui-source "$UI_SOURCE" \
  --expected-ui-commit "$ui_commit" --expected-ui-diff-sha256 "$ui_diff_sha" \
  "${feature_builder_args[@]}" \
  --wmt-config-helper "$CONNECTIVITY_HELPERS/wmt_configure" \
  --wmt-responder "$CONNECTIVITY_HELPERS/wmt_responder" \
  --wmt-bt-on "$CONNECTIVITY_HELPERS/wmt_bt_on" \
  --wmt-stock-compat "$CONNECTIVITY_HELPERS/wmt_stock_compat" \
  --wmt-launcher "$CONNECTIVITY_HELPERS/wmt_launcher" \
  --wpa-supplicant "$WPA_SUPPLICANT" \
  --wpa-source-metadata "$RUN/wpa-supplicant-source.json" \
  --wifi-config "$IMAGE_WIFI_CONFIG" \
  "${ssh_builder_args[@]}" \
  --zimage "$RUN/$KERNEL_IMAGE_NAME" --expected-zimage-sha256 "$zsha" \
  --system-map "$RUN/System.map" --expected-system-map-sha256 "$mapsha" \
  --dtb "$IMAGE_DTB" --expected-dtb-sha256 "$IMAGE_DTB_SHA256" \
  --output "$RUN/boot.img" \
  --ramdisk-output "$RUN/boot.ramdisk.cpio.xz" \
  --manifest "$RUN/manifest.json" | tee "$RUN/build.log"
else
  echo "=== packaging canonical ARM64 Lidar recovery image ==="
  # The MT8167 builder builds the MediaTek envelope, appends our DTB
  # and rejects every MT8163-only payload flag, so none is passed.  The SSH
  # bundle is not one of those: Lidar's userspace is the shared ARM32 tree, so
  # the same opt-in dropbear/strict-scp bundle that the MT8163 image carries
  # applies here unchanged.
  platform_args "$BUILDER" --descriptor "$TARGET_DESCRIPTOR_SHA256"
  python3 -B "$BUILDER" "${TARGET_TOOL_ARGS[@]}" \
    --kernel-image "$RUN/$KERNEL_IMAGE_NAME" \
    --kernel-config "$RUN/kernel.config" \
    --dtb "$IMAGE_DTB" --expected-dtb-sha256 "$IMAGE_DTB_SHA256" \
    --adbd "$ADBD_BINARY" --adbd-source-metadata "$ADBD_METADATA" \
    --busybox "$BUSYBOX_OUTPUT/busybox" --expected-busybox-sha256 "$busybox_sha" \
    --musl-loader "$MUSL_LOADER" --expected-musl-loader-sha256 "$musl_loader_sha" \
    --image-profile "$IMAGE_PROFILE" --service-profile "$SERVICE_PROFILE" \
    --update-channel "$UPDATE_CHANNEL" \
    --feature-policy "$FEATURE_POLICY" \
    --bootctl "$OTA_BOOTCTL" \
    --update-verifier "$OTA_VERIFIER" --ota-public-key "$OTA_PUBLIC_KEY" \
    --wifi-patch "$LIDAR_WIFI_PATCH" --wifi-licence "$LIDAR_WIFI_LICENCE" \
    --tinyplay "$RUN/tinyplay" --tinycap "$RUN/tinycap" --tinymix "$RUN/tinymix" \
    --wpa-supplicant "$WPA_SUPPLICANT" \
    --wifi-config "$IMAGE_WIFI_CONFIG" \
    --ui-bundle "$UI_BUNDLE" --ui-source "$UI_SOURCE" \
    --expected-ui-commit "$ui_commit" --expected-ui-diff-sha256 "$ui_diff_sha" \
    --mdns-runtime "$MDNS_RUNTIME_ROOT" \
    "${ssh_builder_args[@]}" \
    "${lidar_thread_builder_args[@]}" \
    --output "$RUN/boot.img" \
    --ramdisk-output "$RUN/boot.ramdisk.cpio.xz" \
    --manifest "$RUN/manifest.json" | tee "$RUN/build.log"
fi

python3 -B - "$RUN/manifest.json" "$LIBREECHO_VOICE_FRONT_END" <<'PY'
import json, sys
with open(sys.argv[1], encoding="utf-8") as stream:
    if json.load(stream).get("voice_front_end", "off") != sys.argv[2]:
        raise SystemExit("ERROR: packaged voice front-end profile mismatch")
PY
bootsha="$(sha256sum "$RUN/boot.img" | awk '{print $1}')"
echo "=== independent image verification ==="
platform_args "$VERIFIER" --descriptor "$TARGET_DESCRIPTOR_SHA256"
connectivity_verifier_args=()
if [[ "$KERNEL_ARCH" == arm ]]; then
  # The MT8163 WMT/connectivity bundle exists only in the arm32 kernel; an
  # arm64 kernel uses its own Wi-Fi and Bluetooth stack.
  connectivity_verifier_args=(--expected-connectivity-bundle mt8163-v181-stock-v1)
  python3 -B "$VERIFIER" "${TARGET_TOOL_ARGS[@]}" \
  --boot-envelope "$BOOT_ENVELOPE" \
  --zimage "$RUN/$KERNEL_IMAGE_NAME" --expected-zimage-sha256 "$zsha" \
  --system-map "$RUN/System.map" --expected-system-map-sha256 "$mapsha" \
  --ramdisk "$RUN/boot.ramdisk.cpio.xz" --manifest "$RUN/manifest.json" \
  --boot-image "$RUN/boot.img" --expected-boot-sha256 "$bootsha" \
  --expected-busybox-sha256 "$busybox_sha" \
  --expected-musl-loader-sha256 "$musl_loader_sha" \
  --expected-adbd-sha256 "$adbd_sha" \
  --expected-dtb-sha256 "$IMAGE_DTB_SHA256" \
  --expected-audio-probe-sha256 "$audio_probe_sha" \
  --expected-tinyplay-sha256 "$tinyplay_sha" \
  --expected-tinycap-sha256 "$tinycap_sha" \
  --expected-tinymix-sha256 "$tinymix_sha" \
  "${feature_verifier_args[@]}" \
  --expected-iwconfig-sha256 "$iwconfig_sha" \
  --expected-wpa-supplicant-sha256 "$wpa_supplicant_sha" \
  --expected-mdns-runtime-manifest-sha256 "$MDNS_RUNTIME_MANIFEST_SHA256" \
  --expected-image-profile "$IMAGE_PROFILE" \
  --expected-service-profile "$SERVICE_PROFILE" \
  --expected-feature-policy "$FEATURE_POLICY" \
  --expected-update-channel "$UPDATE_CHANNEL" \
  --expected-bootctl-sha256 "$ota_bootctl_sha" \
  --expected-update-verifier-sha256 "$ota_verifier_sha" \
  --expected-ota-public-key-sha256 "$ota_public_key_sha" \
  --expected-ui-manifest-sha256 "$ui_manifest_sha" \
  --expected-ui-commit "$ui_commit" --expected-ui-diff-sha256 "$ui_diff_sha" \
  "${ssh_verifier_args[@]}" \
  "${connectivity_verifier_args[@]}" | tee "$RUN/verify.log"
else
  python3 -B "$VERIFIER" "${TARGET_TOOL_ARGS[@]}" \
    --kernel-image "$RUN/$KERNEL_IMAGE_NAME" \
    --kernel-config "$RUN/kernel.config" \
    --dtb "$IMAGE_DTB" --expected-dtb-sha256 "$IMAGE_DTB_SHA256" \
    --ramdisk "$RUN/boot.ramdisk.cpio.xz" --manifest "$RUN/manifest.json" \
    --boot-image "$RUN/boot.img" --expected-boot-sha256 "$bootsha" \
    --expected-busybox-sha256 "$busybox_sha" \
    --expected-musl-loader-sha256 "$musl_loader_sha" \
    --expected-tinyplay-sha256 "$tinyplay_sha" \
    --expected-tinycap-sha256 "$tinycap_sha" \
    --expected-tinymix-sha256 "$tinymix_sha" \
    --expected-wpa-supplicant-sha256 "$wpa_supplicant_sha" \
    --require-wifi-profile \
    --expected-mdns-runtime-manifest-sha256 "$MDNS_RUNTIME_MANIFEST_SHA256" \
    --image-profile "$IMAGE_PROFILE" \
    --service-profile "$SERVICE_PROFILE" \
    --feature-policy "$FEATURE_POLICY" \
    --update-channel "$UPDATE_CHANNEL" \
    --expected-bootctl-sha256 "$ota_bootctl_sha" \
    --expected-update-verifier-sha256 "$ota_verifier_sha" \
    --expected-ota-public-key-sha256 "$ota_public_key_sha" \
    --expected-ui-manifest-sha256 "$ui_manifest_sha" \
    --expected-ui-commit "$ui_commit" --expected-ui-diff-sha256 "$ui_diff_sha" \
    "${ssh_verifier_args[@]}" \
    | tee "$RUN/verify.log"
fi

USERDATA_TREE=
userdata_manifest_sha=
userdata_tree_bytes=
if [[ "$FEATURES_ENABLED" == 1 && "$SOURCE_OFFERS_MODE" == 1 ]]; then
  USERDATA_TREE="$RUN/userdata-tree"
  echo "=== preparing clean production userdata tree ==="
  "$PIPELINE/prepare_userdata_tree.sh" "$RUN" "$USERDATA_TREE" | tee "$RUN/userdata-tree-build.log"
  userdata_manifest_sha="$(sha256sum "$USERDATA_TREE/libreecho/data-manifest.json" | awk '{print $1}')"
  userdata_tree_bytes="$(du -s -B1 "$USERDATA_TREE" | awk '{print $1}')"
  echo "userdata_tree_manifest_sha256=$userdata_manifest_sha"
  echo "userdata_tree_bytes=$userdata_tree_bytes"
elif [[ "$PUBLIC_RELEASE_MODE" == 1 ]]; then
  echo "=== feature userdata excluded by public base policy ==="
else
  echo "=== feature userdata excluded by LIBREECHO_SOURCE_OFFERS=0 ==="
fi

source_offer_index=
source_offer_manifest_sha256=
source_offer_archives=()
if [[ "$FEATURES_ENABLED" == 1 && "$SOURCE_OFFERS_MODE" == 1 ]]; then
  echo "=== snapshotting immutable run-local source-offer relink inputs ==="
  SOURCE_OFFER_RELINK_STAGE="$RUN/source-offer-relink-stage"
  SOURCE_OFFER_RELINK_ROOT="$RUN/components/source-offer-relink"
  rm -rf "$SOURCE_OFFER_RELINK_STAGE" "$SOURCE_OFFER_RELINK_ROOT"
  mkdir -p "$SOURCE_OFFER_RELINK_STAGE"
  snapshot_relink_root() {
    local source=$1 label=$2 destination="$SOURCE_OFFER_RELINK_STAGE/$2"
    local file relative count=0
    [[ -d "$source" && ! -L "$source" ]] || {
      echo "ERROR: unsafe relink snapshot source: $source" >&2
      exit 1
    }
    mkdir -p "$destination"
    while IFS= read -r -d '' file; do
      [[ ! -L "$file" ]] || {
        echo "ERROR: relink snapshot input is a symlink: $file" >&2
        exit 1
      }
      relative=${file#"$source"/}
      mkdir -p "$destination/$(dirname -- "$relative")"
      cp --preserve=mode,timestamps -- "$file" "$destination/$relative"
      count=$((count + 1))
    done < <(find "$source" -type f \( -name '*.o' -o -name '*.a' \) -print0 | LC_ALL=C sort -z)
    ((count > 0)) || {
      echo "ERROR: relink snapshot source contains no objects: $source" >&2
      exit 1
    }
  }
  snapshot_relink_root "$SHERPA_PREFIX" sherpa
  snapshot_relink_root "$ORT_PREFIX" onnxruntime
  snapshot_relink_root "$ORT_BUILD" onnxruntime-build
  snapshot_relink_root "$FLITE_SOURCE/build/arm-linux-gnueabihf" \
    flite-root/build/arm-linux-gnueabihf
  snapshot_relink_root "$SPEEX_PREFIX" speexdsp
  snapshot_relink_root "$CORE_RUNTIME_SYSROOT/lib" core-runtime-root/lib
  snapshot_relink_root "$CORE_GCC_LIBDIR" gcc-runtime
  source_offer_relink_key="$(component_cache_key source-offer-relink \
    --value "contract=complete-relink-snapshot-v1" \
    --tree "source-offer-relink=$SOURCE_OFFER_RELINK_STAGE")"
  component_materialize source-offer-relink "$source_offer_relink_key" rebuilt \
    "$SOURCE_OFFER_RELINK_STAGE" "$SOURCE_OFFER_RELINK_ROOT"
  rm -rf "$SOURCE_OFFER_RELINK_STAGE"

  echo "=== assembling corresponding-source and relink offers ==="
  "$ASSEMBLE_SOURCE_OFFERS" "$RUN" "$TOOLING_SRC" "$UI_SOURCE" \
    "$INPUTS" "$SOURCE_OFFER_INPUTS" "$SOURCE_OFFER_RELINK_ROOT/sherpa" \
    "$SOURCE_OFFER_RELINK_ROOT/onnxruntime" \
    "$SOURCE_OFFER_RELINK_ROOT/onnxruntime-build" \
    "$SOURCE_OFFER_RELINK_ROOT/flite-root" "$SOURCE_OFFER_RELINK_ROOT/speexdsp" \
    "$WAKE_ET_PREFIX" "$WAKE_SPEEX_PREFIX" \
    "$SOURCE_OFFER_RELINK_ROOT/core-runtime-root" \
    "$SOURCE_OFFER_RELINK_ROOT/gcc-runtime" \
    "$FEATURE_POLICY" \
    | tee "$RUN/source-offer-build.log"
  source_offer_index="$RUN/source-offers/source-offer-index.json"
  source_offer_manifest_sha256="$(sha256sum "$source_offer_index" | awk '{print $1}')"
  source_offer_archives=(
    "$RUN/source-offers/core-runtime-closure.source-offer.tar.gz"
    "$RUN/source-offers/airplay-payload.source-offer.tar.gz"
    "$RUN/source-offers/stt-payload.source-offer.tar.gz"
    "$RUN/source-offers/tts-payload.source-offer.tar.gz"
    "$RUN/source-offers/assistant-payload.source-offer.tar.gz"
  )
  if [[ "$WAKEWORD_ENABLED" == 1 ]]; then
    source_offer_archives+=("$RUN/source-offers/wakeword-payload.source-offer.tar.gz")
  fi
  for source_offer in "${source_offer_archives[@]}"; do
    [[ -f "$source_offer" && ! -L "$source_offer" ]] || {
      echo "ERROR: source-offer assembly is incomplete: $source_offer" >&2
      exit 1
    }
  done
  echo "source_offer_manifest_sha256=$source_offer_manifest_sha256"
fi

feature_plan=
feature_asset_inventory=
feature_candidate_catalog=
if [[ "$OTA_FORMAT" == v3 ]]; then
  [[ "$FEATURES_ENABLED" == 1 && "$WAKEWORD_ENABLED" == 1 && "$SERVICE_PROFILE" == production ]] || {
    echo "ERROR: OTA v3 requires the complete five-feature production catalog; feature-only builds are rejected" >&2
    exit 1
  }
  feature_candidate_catalog="$RUN/feature-candidate-catalog.json"
  feature_plan="$RUN/feature-plan.json"
  feature_asset_inventory="$RUN/feature-assets.json"
  if [[ "$KERNEL_ARCH" == arm ]]; then
  python3 - "$RUN/manifest.json" "$feature_candidate_catalog" \
    airplay2 "$AIRPLAY_PAYLOAD" "$AIRPLAY_FEATURE_MANIFEST" \
    tts "$TTS_PAYLOAD" "$TTS_FEATURE_MANIFEST" \
    wakeword "$WAKE_PAYLOAD" "$WAKE_FEATURE_MANIFEST" \
    stt "$STT_PAYLOAD" "$STT_FEATURE_MANIFEST" \
    assistant "$ASSISTANT_PAYLOAD" "$ASSISTANT_FEATURE_MANIFEST" <<'PY'
import hashlib, json, pathlib, sys
manifest_path, output_path = map(pathlib.Path, sys.argv[1:3])
args = sys.argv[3:]
manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
features = {}
for offset in range(0, len(args), 3):
    feature, payload_name, feature_manifest_name = args[offset:offset + 3]
    manifest_feature = "airplay" if feature == "airplay2" else feature
    payload = pathlib.Path(payload_name)
    feature_manifest = pathlib.Path(feature_manifest_name)
    feature_record = manifest.get(manifest_feature)
    record = feature_record.get("payload", {}) if isinstance(feature_record, dict) else {}
    if (payload.is_symlink() or not payload.is_file() or
            feature_manifest.is_symlink() or not feature_manifest.is_file() or
            not isinstance(record, dict) or record.get("filename") != payload.name):
        raise SystemExit(f"ERROR: image manifest has no complete feature identity: {feature}")
    payload_hash = hashlib.sha256(payload.read_bytes()).hexdigest()
    manifest_hash = hashlib.sha256(feature_manifest.read_bytes()).hexdigest()
    if (record.get("sha256") != payload_hash or record.get("size") != payload.stat().st_size or
            record.get("manifest_sha256") != manifest_hash):
        raise SystemExit(f"ERROR: feature payload identity changed after image verification: {feature}")
    features[feature] = {
        "payload": {"path": str(payload), "sha256": payload_hash, "size": payload.stat().st_size},
        "manifest": {"path": str(feature_manifest), "sha256": manifest_hash, "size": feature_manifest.stat().st_size},
    }
target = __import__("os").environ["LIBREECHO_TARGET"]
catalog = {"features": features}
if target != "radar_puffin": catalog["board"] = target
output_path.write_text(json.dumps(catalog, indent=2, sort_keys=True) + "\n", encoding="utf-8")
PY
  else
  # Lidar feature payloads are OTA-only: the boot image manifest carries no
  # feature records, so the catalog is built from the payload/manifest pairs.
  python3 - "$feature_candidate_catalog" "$TARGET" \
    airplay2 "$AIRPLAY_PAYLOAD" "$AIRPLAY_FEATURE_MANIFEST" \
    tts "$TTS_PAYLOAD" "$TTS_FEATURE_MANIFEST" \
    wakeword "$WAKE_PAYLOAD" "$WAKE_FEATURE_MANIFEST" \
    stt "$STT_PAYLOAD" "$STT_FEATURE_MANIFEST" \
    assistant "$ASSISTANT_PAYLOAD" "$ASSISTANT_FEATURE_MANIFEST" <<'PY'
import hashlib, json, pathlib, sys
output_path = pathlib.Path(sys.argv[1])
target = sys.argv[2]
args = sys.argv[3:]
catalog = {"board": target, "features": {}}
for offset in range(0, len(args), 3):
    feature, payload_name, manifest_name = args[offset:offset + 3]
    payload = pathlib.Path(payload_name)
    manifest_path = pathlib.Path(manifest_name)
    if (payload.is_symlink() or not payload.is_file() or
            manifest_path.is_symlink() or not manifest_path.is_file()):
        raise SystemExit(f"ERROR: Lidar feature payload is missing: {feature}")
    identity = json.loads(manifest_path.read_text(encoding="utf-8"))
    named = identity.get("payload")
    digest = hashlib.sha256(payload.read_bytes()).hexdigest()
    if (not isinstance(named, dict) or named.get("filename") != payload.name or
            named.get("sha256") != digest or named.get("size") != payload.stat().st_size):
        raise SystemExit(f"ERROR: Lidar feature payload/manifest identity mismatch: {feature}")
    catalog["features"][feature] = {
        "payload": {"path": str(payload.resolve()), "sha256": digest, "size": payload.stat().st_size},
        "manifest": {"path": str(manifest_path.resolve()),
                     "sha256": hashlib.sha256(manifest_path.read_bytes()).hexdigest(),
                     "size": manifest_path.stat().st_size},
    }
output_path.write_text(json.dumps(catalog, indent=2, sort_keys=True) + "\n", encoding="utf-8")
PY
  fi
  python3 -B "$PIPELINE/ci/plan-target-manifest.py" \
    --target "$TARGET" --candidate-catalog "$feature_candidate_catalog" \
    --boot-image "$RUN/boot.img" --release "$OTA_TARGET_RELEASE_TAG" \
    --version "$OTA_RELEASE" --update-channel "$UPDATE_CHANNEL" --config-schema 1 \
    --output "$RUN/target.manifest" --asset-output-dir "$RUN/ota-assets" \
    | tee "$RUN/feature-plan.log"
fi

if [[ "$OTA_FORMAT" == v3 ]]; then install -m 0644 "$OTA_PUBLIC_KEY" "$RUN/ota-public-key.hex"; fi
ota_bundle=
ota_bundle_sha=
if [[ "$IMAGE_PROFILE" == ota && "$OTA_SIGNING_MODE" == local ]]; then
  echo "=== creating signed LibreEcho OTA bundle ==="
  ota_bundle="$RUN/libreecho-${run_id}.ota.tar"
  if [[ "$OTA_FORMAT" == v3 ]]; then
    install -m 0644 "$OTA_PUBLIC_KEY" "$RUN/ota-public-key.hex"
    python3 -B "$PIPELINE/ci/ota_v3_product.py" --run "$RUN" \
      --signing-key "$OTA_SIGNING_KEY" --public-key "$OTA_PUBLIC_KEY" \
      --expected-key-sha256 "$OTA_EXPECTED_PUBLIC_KEY_SHA256" --output "$ota_bundle" \
      | tee "$RUN/ota-bundle.log"
  else
    ota_args=(
      --format "$OTA_FORMAT"
      --boot-image "$RUN/boot.img" --build-manifest "$RUN/manifest.json"
      --signing-key "$OTA_SIGNING_KEY" --public-key "$OTA_PUBLIC_KEY"
      --service-profile "$SERVICE_PROFILE" --feature-policy "$FEATURE_POLICY"
      --update-channel "$UPDATE_CHANNEL" --output "$ota_bundle"
      --version "$run_id"
    )
    platform_args "$OTA_DIR/make_ota_bundle.py"
    python3 -B "$OTA_DIR/make_ota_bundle.py" "${TARGET_TOOL_ARGS[@]}" "${ota_args[@]}" | tee "$RUN/ota-bundle.log"
  fi
  ota_bundle_sha="$(sha256sum "$ota_bundle" | awk '{print $1}')"
fi

[[ -f "$COMPONENTS_MANIFEST" && ! -L "$COMPONENTS_MANIFEST" ]] || {
  echo "ERROR: run-local component manifest is missing" >&2
  exit 1
}
cp -- "$COMPONENT_TIMING_FILE" "$RUN/component-timing.log"
cp -- "$COMPONENT_IDENTITY_FILE" "$RUN/component-identities.log"
component_timing_sha="$(sha256sum "$RUN/component-timing.log" | awk '{print $1}')"
component_identities_sha="$(sha256sum "$RUN/component-identities.log" | awk '{print $1}')"
components_manifest_sha="$(sha256sum "$COMPONENTS_MANIFEST" | awk '{print $1}')"

boot_envelope_record=
lidar_image_record=
lidar_radio_record=
if [[ "$KERNEL_ARCH" == arm ]]; then
  boot_envelope_record="boot_envelope=$BOOT_ENVELOPE
boot_envelope_sha256=$(sha256sum "$BOOT_ENVELOPE" | awk '{print $1}')"
else
  # Lidar images carry no stock boot image: the MT8167 builder generates its
  # own MediaTek header and appends our DTB. Only the public MT7668 Wi-Fi pair
  # is recorded here, by path and digest.
  lidar_wifi_patch_sha="$(sha256sum "$LIDAR_WIFI_PATCH" | awk '{print $1}')"
  lidar_wifi_licence_sha="$(sha256sum "$LIDAR_WIFI_LICENCE" | awk '{print $1}')"
  lidar_image_record="lidar_wifi_patch=$LIDAR_WIFI_PATCH
lidar_wifi_patch_sha256=$lidar_wifi_patch_sha
lidar_wifi_licence=$LIDAR_WIFI_LICENCE
lidar_wifi_licence_sha256=$lidar_wifi_licence_sha"
  lidar_radio_record="lidar_efr32=$LIDAR_EFR32_BINARY
lidar_efr32_sha256=$lidar_efr32_sha
otbr_agent=$OTBR_AGENT
otbr_agent_sha256=$otbr_agent_sha"
fi

cat > "$RUN/provenance.txt" <<EOF
schema=1
board=$TARGET
target_descriptor_sha256=$TARGET_DESCRIPTOR_SHA256
status=PREPARED_NOT_FLASHED
image_profile=$IMAGE_PROFILE
service_profile=$SERVICE_PROFILE
feature_policy=$FEATURE_POLICY
update_channel=$UPDATE_CHANNEL
run_id=$run_id
public_release_mode=$PUBLIC_RELEASE_MODE
build_source=$PIPELINE
build_git_head=$build_head
build_git_state=$build_state
build_git_diff_sha256=$build_diffsha
product_source=$PRODUCT_SRC
product_git_head=$product_head
product_git_state=$product_state
product_git_diff_sha256=$product_diffsha
kernel_source=$KERNEL_SRC
tooling_source=$TOOLING_SRC
tooling_git_head=$tooling_head
tooling_git_state=$tooling_state
tooling_git_diff_sha256=$tooling_diffsha
kernel_git_head=$head
kernel_git_state=$dirty
kernel_git_diff_sha256=$kernel_diffsha
kernel_config=$RUN/kernel.config
kernel_config_sha256=$kernel_config_sha
expected_dtb_sha256=$IMAGE_DTB_SHA256
zimage=$RUN/$KERNEL_IMAGE_NAME
zimage_sha256=$zsha
system_map=$RUN/System.map
system_map_sha256=$mapsha
boot_image=$RUN/boot.img
boot_image_sha256=$bootsha
$boot_envelope_record
$lidar_image_record
$lidar_radio_record
components_manifest=$COMPONENTS_MANIFEST
components_manifest_sha256=$components_manifest_sha
component_timing=$RUN/component-timing.log
component_timing_sha256=$component_timing_sha
component_identities=$RUN/component-identities.log
component_identities_sha256=$component_identities_sha
busybox=$BUSYBOX_OUTPUT/busybox
busybox_sha256=$busybox_sha
busybox_source_metadata=$RUN/busybox-source.json
musl_loader=$MUSL_LOADER
musl_loader_sha256=$musl_loader_sha
musl_source_metadata=$RUN/musl-source.json
wpa_supplicant=$WPA_SUPPLICANT
wpa_supplicant_sha256=$wpa_supplicant_sha
wpa_supplicant_source_metadata=$RUN/wpa-supplicant-source.json
connectivity_source_metadata=$RUN/connectivity-source.json
tinyalsa_source_metadata=$RUN/tinyalsa-source.json
wireless_tools_source_metadata=$RUN/wireless-tools-source.json
wireless_regdb_source_metadata=$RUN/wireless-regdb-source.json
libsodium_source_metadata=$RUN/libsodium-source.json
mbedtls_prefix=$MBEDTLS_OUTPUT
mbedtls_source_metadata=$RUN/mbedtls-source.json
mbedtls_source_sha256=$mbedtls_archive_sha
mbedtls_component_key=$mbedtls_cache_key
audio_probe=$RUN/audio_probe
audio_probe_sha256=$audio_probe_sha
tinyplay=$RUN/tinyplay
tinyplay_sha256=$tinyplay_sha
tinycap=$RUN/tinycap
tinycap_sha256=$tinycap_sha
tinymix=$RUN/tinymix
tinymix_sha256=$tinymix_sha
iwconfig=$RUN/iwconfig
iwconfig_sha256=$iwconfig_sha
airplay_payload=$AIRPLAY_PAYLOAD
airplay_payload_sha256=$airplay_payload_sha
airplay_payload_size=$airplay_payload_size
airplay_feature_manifest=$AIRPLAY_FEATURE_MANIFEST
airplay_feature_manifest_sha256=$airplay_feature_manifest_sha
airplay_audio_contract=$RUN/airplay-audio-contract.log
airplay_audio_contract_sha256=$airplay_audio_contract_sha
tts_payload=$TTS_PAYLOAD
tts_payload_sha256=$tts_payload_sha
tts_payload_size=$tts_payload_size
tts_feature_manifest=$TTS_FEATURE_MANIFEST
tts_feature_manifest_sha256=$tts_feature_manifest_sha
wakeword_payload=$WAKE_PAYLOAD
wakeword_payload_sha256=$wake_payload_sha
wakeword_payload_size=$wake_payload_size
wakeword_feature_manifest=$WAKE_FEATURE_MANIFEST
wakeword_feature_manifest_sha256=$wake_feature_manifest_sha
stt_payload=$STT_PAYLOAD
stt_payload_sha256=$stt_payload_sha
stt_payload_size=$stt_payload_size
stt_feature_manifest=$STT_FEATURE_MANIFEST
stt_feature_manifest_sha256=$stt_feature_manifest_sha
assistant_payload=$ASSISTANT_PAYLOAD
assistant_payload_sha256=$assistant_payload_sha
assistant_payload_size=$assistant_payload_size
assistant_feature_manifest=$ASSISTANT_FEATURE_MANIFEST
assistant_feature_manifest_sha256=$assistant_feature_manifest_sha
ui_source=$UI_SOURCE
ui_commit=$ui_commit
ui_diff_sha256=$ui_diff_sha
ui_manifest=$UI_MANIFEST
ui_manifest_sha256=$ui_manifest_sha
ssh_enabled=$SSH_ENABLED
dropbear_sha256=$dropbear_sha
dropbearkey_sha256=$dropbearkey_sha
scp_sha256=$scp_sha
manifest=$RUN/manifest.json
userdata_tree=$USERDATA_TREE
userdata_tree_manifest_sha256=$userdata_manifest_sha
userdata_tree_bytes=$userdata_tree_bytes
source_offer_index=$source_offer_index
source_offer_manifest_sha256=$source_offer_manifest_sha256
verifier=$RUN/verify.log
marker_contract=PASS
ota_bootctl_sha256=$ota_bootctl_sha
ota_update_verifier_sha256=$ota_verifier_sha
ota_public_key_sha256=$ota_public_key_sha
ota_expected_public_key_sha256=$OTA_EXPECTED_PUBLIC_KEY_SHA256
ota_signing_mode=$OTA_SIGNING_MODE
ota_format=$OTA_FORMAT
ota_release=$OTA_RELEASE
feature_candidate_catalog=$feature_candidate_catalog
feature_plan=$feature_plan
feature_asset_inventory=$feature_asset_inventory
feature_asset_dir=${RUN}/ota-assets
ota_bundle=$ota_bundle
ota_bundle_sha256=$ota_bundle_sha
EOF
provenance_sha="$(sha256sum "$RUN/provenance.txt" | awk '{print $1}')"

tmp_current="$OUT/.CURRENT.$$"
cat > "$tmp_current" <<EOF
schema=1
board=$TARGET
target_descriptor_sha256=$TARGET_DESCRIPTOR_SHA256
status=PREPARED_NOT_FLASHED
image_profile=$IMAGE_PROFILE
service_profile=$SERVICE_PROFILE
feature_policy=$FEATURE_POLICY
update_channel=$UPDATE_CHANNEL
run_id=$run_id
public_release_mode=$PUBLIC_RELEASE_MODE
build_source=$PIPELINE
build_git_head=$build_head
build_git_state=$build_state
build_git_diff_sha256=$build_diffsha
product_source=$PRODUCT_SRC
product_git_head=$product_head
product_git_state=$product_state
product_git_diff_sha256=$product_diffsha
kernel_source=$KERNEL_SRC
tooling_source=$TOOLING_SRC
tooling_git_head=$tooling_head
tooling_git_state=$tooling_state
tooling_git_diff_sha256=$tooling_diffsha
kernel_git_diff_sha256=$kernel_diffsha
kernel_config=$RUN/kernel.config
kernel_config_sha256=$kernel_config_sha
expected_dtb_sha256=$IMAGE_DTB_SHA256
run_dir=$RUN
boot_image=$RUN/boot.img
boot_image_sha256=$bootsha
$boot_envelope_record
$lidar_image_record
$lidar_radio_record
components_manifest=$COMPONENTS_MANIFEST
components_manifest_sha256=$components_manifest_sha
component_timing=$RUN/component-timing.log
component_timing_sha256=$component_timing_sha
component_identities=$RUN/component-identities.log
component_identities_sha256=$component_identities_sha
provenance=$RUN/provenance.txt
provenance_sha256=$provenance_sha
busybox=$BUSYBOX_OUTPUT/busybox
busybox_sha256=$busybox_sha
busybox_source_metadata=$RUN/busybox-source.json
musl_loader=$MUSL_LOADER
musl_loader_sha256=$musl_loader_sha
musl_source_metadata=$RUN/musl-source.json
wpa_supplicant=$WPA_SUPPLICANT
wpa_supplicant_sha256=$wpa_supplicant_sha
wpa_supplicant_source_metadata=$RUN/wpa-supplicant-source.json
connectivity_source_metadata=$RUN/connectivity-source.json
tinyalsa_source_metadata=$RUN/tinyalsa-source.json
wireless_tools_source_metadata=$RUN/wireless-tools-source.json
wireless_regdb_source_metadata=$RUN/wireless-regdb-source.json
libsodium_source_metadata=$RUN/libsodium-source.json
mbedtls_prefix=$MBEDTLS_OUTPUT
mbedtls_source_metadata=$RUN/mbedtls-source.json
mbedtls_source_sha256=$mbedtls_archive_sha
mbedtls_component_key=$mbedtls_cache_key
audio_probe=$RUN/audio_probe
audio_probe_sha256=$audio_probe_sha
tinyplay=$RUN/tinyplay
tinyplay_sha256=$tinyplay_sha
tinycap=$RUN/tinycap
tinycap_sha256=$tinycap_sha
tinymix=$RUN/tinymix
tinymix_sha256=$tinymix_sha
iwconfig=$RUN/iwconfig
iwconfig_sha256=$iwconfig_sha
airplay_payload=$AIRPLAY_PAYLOAD
airplay_payload_sha256=$airplay_payload_sha
airplay_payload_size=$airplay_payload_size
airplay_feature_manifest=$AIRPLAY_FEATURE_MANIFEST
airplay_feature_manifest_sha256=$airplay_feature_manifest_sha
airplay_audio_contract=$RUN/airplay-audio-contract.log
airplay_audio_contract_sha256=$airplay_audio_contract_sha
tts_payload=$TTS_PAYLOAD
tts_payload_sha256=$tts_payload_sha
tts_payload_size=$tts_payload_size
tts_feature_manifest=$TTS_FEATURE_MANIFEST
tts_feature_manifest_sha256=$tts_feature_manifest_sha
wakeword_payload=$WAKE_PAYLOAD
wakeword_payload_sha256=$wake_payload_sha
wakeword_payload_size=$wake_payload_size
wakeword_feature_manifest=$WAKE_FEATURE_MANIFEST
wakeword_feature_manifest_sha256=$wake_feature_manifest_sha
stt_payload=$STT_PAYLOAD
stt_payload_sha256=$stt_payload_sha
stt_payload_size=$stt_payload_size
stt_feature_manifest=$STT_FEATURE_MANIFEST
stt_feature_manifest_sha256=$stt_feature_manifest_sha
assistant_payload=$ASSISTANT_PAYLOAD
assistant_payload_sha256=$assistant_payload_sha
assistant_payload_size=$assistant_payload_size
assistant_feature_manifest=$ASSISTANT_FEATURE_MANIFEST
assistant_feature_manifest_sha256=$assistant_feature_manifest_sha
ui_source=$UI_SOURCE
ui_commit=$ui_commit
ui_diff_sha256=$ui_diff_sha
ui_manifest=$UI_MANIFEST
ui_manifest_sha256=$ui_manifest_sha
ssh_enabled=$SSH_ENABLED
dropbear_sha256=$dropbear_sha
dropbearkey_sha256=$dropbearkey_sha
scp_sha256=$scp_sha
zimage=$RUN/$KERNEL_IMAGE_NAME
zimage_sha256=$zsha
system_map=$RUN/System.map
system_map_sha256=$mapsha
manifest=$RUN/manifest.json
userdata_tree=$USERDATA_TREE
userdata_tree_manifest_sha256=$userdata_manifest_sha
userdata_tree_bytes=$userdata_tree_bytes
source_offer_index=$source_offer_index
source_offer_manifest_sha256=$source_offer_manifest_sha256
ramdisk=$RUN/boot.ramdisk.cpio.xz
ota_bootctl_sha256=$ota_bootctl_sha
ota_update_verifier_sha256=$ota_verifier_sha
ota_public_key_sha256=$ota_public_key_sha
ota_expected_public_key_sha256=$OTA_EXPECTED_PUBLIC_KEY_SHA256
ota_signing_mode=$OTA_SIGNING_MODE
ota_format=$OTA_FORMAT
ota_release=$OTA_RELEASE
feature_candidate_catalog=$feature_candidate_catalog
feature_plan=$feature_plan
feature_asset_inventory=$feature_asset_inventory
feature_asset_dir=${RUN}/ota-assets
ota_bundle=$ota_bundle
ota_bundle_sha256=$ota_bundle_sha
EOF
cp -- "$tmp_current" "$RUN/CURRENT.candidate"
if ((publish_current)); then
  mv -f -- "$tmp_current" "$OUT/CURRENT"
  ln -sfn -- "$RUN" "$OUT/current"
else
  rm -f -- "$tmp_current"
fi

echo
echo "BUILD COMPLETE"
echo "run=$RUN"
echo "boot=$RUN/boot.img"
echo "boot_sha256=$bootsha"
echo "candidate_record=$RUN/CURRENT.candidate"
echo "published_current=$publish_current"
echo "status=PREPARED_NOT_FLASHED"
)
for package_target in "${selected_targets[@]}"; do
  package_target_image "$package_target"
done
