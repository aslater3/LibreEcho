#!/usr/bin/env bash
# Publish one fully prepared stable Product release.
set -euo pipefail

: "${RELEASE_TAG:?set RELEASE_TAG}"
: "${RELEASE_DIR:?set RELEASE_DIR}"
: "${RELEASE_NOTES:?set RELEASE_NOTES}"
: "${HEAD_SHA:?set HEAD_SHA}"

[[ "$RELEASE_TAG" =~ ^(radar-puffin|libreecho)-v[0-9]+\.[0-9]+\.[0-9]+$ ]] || {
  echo "ERROR: invalid stable release tag" >&2
  exit 1
}
[[ -d "$RELEASE_DIR" && ! -L "$RELEASE_DIR" ]] || {
  echo "ERROR: invalid stable release directory" >&2
  exit 1
}
[[ "$HEAD_SHA" =~ ^[0-9a-f]{40}$ ]] || {
  echo "ERROR: invalid Product commit" >&2
  exit 1
}

# The pre-mutation gate validates libreecho-${RELEASE_TAG}.ota.tar and the full
# immutable asset set before this script can call gh.
python3 "$(dirname "$0")/validate-stable-publisher.py" \
  --release-dir "$RELEASE_DIR" --release-tag "$RELEASE_TAG"

mapfile -t assets < <(find "$RELEASE_DIR" -maxdepth 1 -type f -printf '%f\n' | sort)

if [[ "${PUBLISH_DRY_RUN:-0}" == 1 ]]; then
  echo "stable_release_publish=PREPARED_NOT_PUBLISHED tag=$RELEASE_TAG assets=${#assets[@]}"
  exit 0
fi
: "${GH_TOKEN:?set GH_TOKEN}"

# One fixed-name OTA alias per target (Radar keeps the legacy
# libreecho-radar-puffin-stable.ota.tar). The pre-mutation publisher gate has
# already proved each alias is the target's versioned bundle; here only the
# inventory membership is rechecked over the actual assembled set.
mapfile -t ota_aliases < <(find "$RELEASE_DIR" -maxdepth 1 -type f -name 'libreecho-*-stable.ota.tar' -printf '%f\n' | sort)
test "${#ota_aliases[@]}" -ge 1 || {
  echo "ERROR: stable OTA alias missing" >&2
  exit 1
}
mapfile -t target_sums < <(find "$RELEASE_DIR" -maxdepth 1 -type f -name '*-SHA256SUMS' \
  ! -name '*-TWRPINSTALL-SHA256SUMS' -printf '%f\n' | sort)
test "${#target_sums[@]}" -ge 1 || {
  echo "ERROR: stable release is missing its target checksum inventory" >&2
  exit 1
}
for name in "${ota_aliases[@]}"; do
  listed=0
  for sums in "${target_sums[@]}"; do
    if grep -Eq "^[0-9a-f]{64}  ${name//./\\.}\$" "$RELEASE_DIR/$sums"; then
      listed=1
    fi
  done
  test "$listed" = 1 || {
    echo "ERROR: stable OTA alias is missing from SHA256SUMS: $name" >&2
    exit 1
  }
done

api="repos/${GITHUB_REPOSITORY}"
verify_tag_ref() {
  gh api "$api/git/ref/tags/$RELEASE_TAG" |
    jq -e --arg sha "$HEAD_SHA" '.object.type == "commit" and .object.sha == $sha' >/dev/null
}
if ! gh api "$api/git/ref/tags/$RELEASE_TAG" >/dev/null 2>&1; then
  gh api --method POST "$api/git/refs" \
    -f ref="refs/tags/$RELEASE_TAG" -f sha="$HEAD_SHA" >/dev/null
fi
verify_tag_ref

mapfile -t release_ids < <(gh api "$api/releases?per_page=100" --paginate \
  --jq ".[] | select(.tag_name == \"$RELEASE_TAG\") | .id")
test "${#release_ids[@]}" -le 1
release_id="${release_ids[0]:-}"
if [[ -z "$release_id" ]]; then
  gh release create "$RELEASE_TAG" \
    --target "$HEAD_SHA" \
    --title "LibreEcho $RELEASE_TAG" \
    --notes-file "$RELEASE_NOTES" \
    --draft
  release_id="$(gh release view "$RELEASE_TAG" --json databaseId --jq .databaseId)"
else
  release_json="$(gh api "$api/releases/$release_id")"
  jq -e '.draft == true and .prerelease == false' <<<"$release_json" >/dev/null || {
    echo "ERROR: stable release already exists and is not a draft" >&2
    exit 1
  }
fi

gh api "$api/releases/$release_id/assets" --paginate --jq '.[].id' |
  while read -r asset_id; do
    gh api --method DELETE "$api/releases/assets/$asset_id" >/dev/null
done
for asset in "${assets[@]}"; do
  gh release upload "$RELEASE_TAG" "$RELEASE_DIR/$asset"
done

actual="$(gh release view "$RELEASE_TAG" --json assets --jq '.assets | map(.name) | sort | join("\n")')"
expected="$(printf '%s\n' "${assets[@]}" | sort)"
test "$actual" = "$expected"
gh api --method PATCH "$api/releases/$release_id" \
  -F draft=false -F prerelease=false -F make_latest=true >/dev/null
gh api "$api/releases/$release_id" |
  jq -e '.draft == false and .prerelease == false' >/dev/null
echo "stable_release_publish=PASS tag=$RELEASE_TAG assets=${#assets[@]}"
