#!/usr/bin/env bash
# Print the sha256 of the image inputs' git tree listing.
#
# The image inputs are the files under build/container,
# build/ci/provision-host.sh and build/inputs/reviewed/python-wheels. The
# digest of `git ls-tree -r` output for those paths is the image's input
# identity: it becomes the org.libreecho.image.inputs label and the
# inputs-<digest> tag, so a consumer can tell when its pinned digest is stale.
#
# usage: inputs-digest.sh [REV]   (REV defaults to HEAD)
set -euo pipefail

repo="$(git -C "$(dirname -- "${BASH_SOURCE[0]}")" rev-parse --show-toplevel)"
rev="${1:-HEAD}"

git -C "$repo" ls-tree -r "$rev" -- \
  build/container \
  build/ci/provision-host.sh \
  build/inputs/reviewed/python-wheels |
  sha256sum |
  cut -d' ' -f1
