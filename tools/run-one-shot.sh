#!/usr/bin/env bash
# Verify the exact Product installer before executing it.
set -euo pipefail

TAG="${1:-latest}"
shift || true
action=one-shot
if [[ "${1:-}" == --continue ]]; then
  [[ "$TAG" != latest ]] || { echo "ERROR: continuation requires the saved immutable release tag, not latest" >&2; exit 2; }
  action=continue-one-shot
  shift
fi
repo="${LIBREECHO_RELEASE_REPOSITORY:-aslater3/LibreEcho}"
target="${LIBREECHO_TARGET:-}"
fastboot_bin=fastboot
adb_bin=adb
serial=auto
state_root="$HOME/.local/state/libreecho-installer"
install_id=default
reinstall=0
options=("$@")
# An empty value usually means an unset shell variable such as "$SERIAL" (#360).
option_value() {
  local value="${options[i+1]-}"
  if [[ -z "$value" || "$value" == --* ]]; then
    echo "ERROR: $1 needs a value${2:+ ($2)}" >&2
    exit 2
  fi
  printf '%s' "$value"
}
for ((i=0; i<${#options[@]}; i++)); do
  case "${options[i]}" in
    --reinstall) reinstall=1 ;;
    --target) target="$(option_value --target)" ;;
    --fastboot-bin) fastboot_bin="$(option_value --fastboot-bin)" ;;
    --adb-bin) adb_bin="$(option_value --adb-bin)" ;;
    --fastboot-serial) serial="$(option_value --fastboot-serial \
      "set SERIAL to the device serial from 'fastboot devices' or 'adb devices', or pass auto")" ;;
    --amonet-zip) option_value --amonet-zip "path to the pinned Amonet ZIP" >/dev/null ;;
    --lidar-backup-dir) option_value --lidar-backup-dir "host directory for the Lidar boot-chain backup" >/dev/null ;;
    --state-root) state_root="$(option_value --state-root)" ;;
    --install-id) install_id="$(option_value --install-id)" ;;
  esac
done
# A continuation already knows its board: the device may be in TWRP/recovery or
# booted LibreEcho, where no fastboot product is available to auto-detect.
# --reinstall usually starts from a running LibreEcho device (no fastboot product),
# so it reads the board the same way.
if [[ "$reinstall" == 1 && "$action" != one-shot ]]; then
  echo "ERROR: --reinstall is a one-shot option; do not combine it with --continue" >&2; exit 2
fi
if [[ -z "$target" && ( "$action" == continue-one-shot || "$reinstall" == 1 ) ]]; then
  state_file="$state_root/$install_id/state.json"
  if [[ -f "$state_file" && ! -L "$state_file" ]]; then
    target="$(python3 -c '
import json, sys
board = json.load(open(sys.argv[1])).get("board", "radar_puffin")
print(board if board in ("radar_puffin", "biscuit", "lidar") else "")
' "$state_file")"
    if [[ -n "$target" ]]; then echo "Target from saved installer state: $target"; fi
  fi
fi
# Recovery identity is usable only for continuation of the requested serial.
# Never infer a fresh fastboot target from an unrelated ADB device.
if [[ -z "$target" && ( "$action" == continue-one-shot || "$reinstall" == 1 ) && "$serial" != auto ]] && command -v "$adb_bin" >/dev/null 2>&1; then
  mapfile -t adb_devices < <("$adb_bin" devices | awk 'NR > 1 && ($2 == "device" || $2 == "recovery") { print $1 }')
  for adb_serial in "${adb_devices[@]}"; do
    [[ "$adb_serial" == "$serial" ]] || continue
    adb_product="$("$adb_bin" -s "$serial" shell 'getprop ro.product.device 2>/dev/null; getprop ro.build.product 2>/dev/null' 2>/dev/null | tr -d '\r' | tr 'A-Z' 'a-z' || true)"
    case "$adb_product" in
      *radar*|*puffin*) target=radar_puffin ;;
      *biscuit*) target=biscuit ;;
      *lidar*) target=lidar ;;
    esac
    if [[ -n "$target" ]]; then echo "Target from bound ADB device identity: $target"; fi
  done
fi
if [[ -z "$target" ]]; then
  if [[ "$serial" == auto ]]; then
    # Count only devices in the fastboot state, as fastboot_devices() in the
    # installer does: newer fastboot prints a trailing empty line (#320).
    mapfile -t devices < <("$fastboot_bin" devices | awk '$2 == "fastboot" {print $1}')
    [[ "${#devices[@]}" == 1 ]] || { echo 'ERROR: specify --target when zero or several fastboot devices are present' >&2; exit 2; }
    serial="${devices[0]}"
  fi
  product="$("$fastboot_bin" -s "$serial" getvar product 2>&1)"
  # Generated Product fastboot mapping; target tests compare the descriptors.
  case "$product" in
    *'product: RADAR'*) target=radar_puffin ;;
    *'product: BISCUIT'*) target=biscuit ;;
    *'product: LIDAR'*) target=lidar ;;
    *) echo 'ERROR: unknown product; explicit --target required' >&2; exit 2 ;;
  esac
fi
# Version or build id of a release tag. Accepts radar-puffin-* and libreecho-*;
# both name the same assets: libreecho-<slug>-<suffix>.
release_suffix() {
  [[ "$1" =~ ^(radar-puffin|libreecho)-(v[0-9]+\.[0-9]+\.[0-9]+|(nightly|build)-[0-9a-f-]+)$ ]] || return 1
  printf '%s\n' "${BASH_REMATCH[2]}"
}

case "$target" in
  radar_puffin) slug=radar-puffin ;;
  lidar) slug=lidar ;;
  biscuit) slug=biscuit ;;
  lidar) slug=lidar ;;
  *) echo "ERROR: unknown target: $target" >&2; exit 2 ;;
esac

if [[ "$TAG" == latest ]]; then
  release_json="$(curl --fail --location --silent --show-error \
    "https://api.github.com/repos/${repo}/releases/latest")"
  TAG="$(printf '%s' "$release_json" | python3 -c '
import json, sys
release = json.load(sys.stdin)
if release.get("draft") or release.get("prerelease"):
    raise SystemExit("latest release is not a published stable release")
print(release.get("tag_name", ""))
')"
  # A repository-global latest is usable ONLY if it contains this target's
  # installation asset. It must never silently select another board.
  expected_prefix="libreecho-$slug-$(release_suffix "$TAG" || true)"
  printf '%s' "$release_json" | python3 -c '
import json,sys
r=json.load(sys.stdin)
if sys.argv[1]+"-initial-install.tar" not in {a["name"] for a in r.get("assets", [])}:
    raise SystemExit("latest stable has no selected-target install; specify an immutable combined release tag")
' "$expected_prefix"
  echo "Resolved target-qualified latest stable release: ${TAG} target=${target}"
fi

if ! suffix="$(release_suffix "$TAG")"; then
  echo "ERROR: invalid release tag: ${TAG:-<missing>}" >&2
  echo "Usage: $0 [latest|RADAR_PUFFIN_RELEASE_TAG] [installer options...]" >&2
  exit 2
fi

base="https://github.com/${repo}/releases/download/${TAG}"
prefix="libreecho-${slug}-${suffix}"
work="$(mktemp -d "${TMPDIR:-/tmp}/libreecho-installer.XXXXXXXX")"
trap 'rm -rf "$work"' EXIT

curl --fail --location --silent --show-error \
  -o "$work/SHA256SUMS" "$base/${prefix}-SHA256SUMS"
curl --fail --location --silent --show-error \
  -o "$work/${prefix}-installer.py" "$base/${prefix}-installer.py"

expected="$(awk -v name="${prefix}-installer.py" '$2 == name { print $1; found=1 } END { if (!found) exit 1 }' "$work/SHA256SUMS")"
[[ "$expected" =~ ^[0-9a-f]{64}$ ]] || {
  echo "ERROR: installer hash is missing or malformed in release inventory" >&2
  exit 1
}
printf '%s  %s\n' "$expected" "$work/${prefix}-installer.py" | sha256sum -c -
echo "Installer checksum verified: ${expected}"
if python3 "$work/${prefix}-installer.py" "$action" --release-tag "$TAG" --target "$target" "$@"; then
  status=0
else
  status=$?
fi
exit "$status"
