"""Product target registry, canonical identity, and legacy-compatible naming."""
from __future__ import annotations

import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DEFAULT = "radar_puffin"
KNOWN_TARGETS = (DEFAULT, "biscuit", "lidar")
# Canonical per-target identity the schema allOf blocks pin: release slug,
# boot-chain products, hardware profile. Kept next to the registry because the
# descriptor loader validates itself and cannot read the schema twice.
IDENTITY = {
    "radar_puffin": ("radar-puffin", ["RADAR"], "radar_puffin@1"),
    "biscuit": ("biscuit", ["BISCUIT"], "biscuit@0"),
    "lidar": ("lidar", ["LIDAR"], "lidar@1"),
}


def _validate(value, schema, label="target"):
    if "const" in schema and value != schema["const"]:
        raise ValueError(f"{label}: invalid constant")
    if "enum" in schema and value not in schema["enum"]:
        raise ValueError(f"{label}: unsupported value")
    for item in schema.get("allOf", []):
        condition = item.get("if")
        if condition is not None:
            try:
                _validate(value, condition, label)
            except ValueError:
                continue
            _validate(value, item["then"], label)
        else:
            _validate(value, item, label)
    kind = schema.get("type")
    valid = {"object": isinstance(value, dict), "array": isinstance(value, list),
             "string": isinstance(value, str), "boolean": isinstance(value, bool)}
    if kind and not valid[kind]:
        raise ValueError(f"{label}: expected {kind}")
    if kind == "object":
        props = schema.get("properties", {})
        if set(schema.get("required", [])) - set(value):
            raise ValueError(f"{label}: missing required fields")
        if schema.get("additionalProperties") is False and set(value) - set(props):
            raise ValueError(f"{label}: unknown fields")
        for key, item in value.items():
            if key in props:
                _validate(item, props[key], label + "." + key)
    if kind == "array":
        if len(value) < schema.get("minItems", 0):
            raise ValueError(f"{label}: empty array")
        if schema.get("uniqueItems") and len({json.dumps(v, sort_keys=True) for v in value}) != len(value):
            raise ValueError(f"{label}: duplicate items")
        for item in value:
            _validate(item, schema["items"], label + "[]")
    if kind == "string" and "pattern" in schema and not re.fullmatch(schema["pattern"], value):
        raise ValueError(f"{label}: malformed string")


def validate_descriptor(value, target=None):
    schema = json.loads((ROOT / "release/target.schema.json").read_text())
    _validate(value, schema)
    identity = value["target_id"]
    if identity not in KNOWN_TARGETS or (target is not None and identity != target):
        raise ValueError("unknown or mismatched target")
    expected = IDENTITY[identity]
    if (value["release_slug"], value["fastboot_products"], value["platform"]["hw_profile"]) != expected:
        raise ValueError("target profile identity mismatch")
    if not isinstance(value["hardware_accepted"], bool):
        raise ValueError("hardware_accepted must be a boolean")
    check_descriptor_family(value, load_families(), identity)
    return value


def load_target(target=DEFAULT):
    if target not in KNOWN_TARGETS:
        raise ValueError(f"unknown target: {target}")
    path = ROOT / "release/targets" / (target + ".json")
    if path.is_symlink() or not path.is_file():
        raise ValueError("target descriptor is unavailable or unsafe")
    return validate_descriptor(json.loads(path.read_text()), target)


def userspace_tools_profile(target=DEFAULT):
    """The tools tree that builds this target's ARM32 userspace components.

    Image tools live under ``tools_profile``; a target whose userspace still
    runs the shared ARM32 stack names that tree separately, because its image
    tools cannot build those components.
    """
    platform = load_target(target)["platform"]
    return platform.get("userspace_tools_profile", platform["tools_profile"])


def hardware_accepted(target=DEFAULT):
    """The target descriptor's hardware-acceptance decision; builds copy it."""
    return load_target(target)["hardware_accepted"] is True


def accepted_targets():
    """Targets whose descriptor allows a stable, publicly offered release."""
    return tuple(target for target in KNOWN_TARGETS if hardware_accepted(target))


LEGACY_VERIFICATION_CONTRACT = "arm32_recovery_image_contract=PASS"


def verification_contract(target=DEFAULT):
    """The PASS line the target's independent Platform image verifier prints.

    A descriptor names it explicitly; the arm32 targets that predate the field
    keep the arm32 contract they have always printed.
    """
    return load_target(target)["platform"].get(
        "verification_contract", LEGACY_VERIFICATION_CONTRACT)


def descriptor_sha256(target=DEFAULT):
    return hashlib.sha256(json.dumps(load_target(target), sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def parse_targets(value):
    targets = value.split(",") if isinstance(value, str) else value
    if not isinstance(targets, list) or not targets or len(set(targets)) != len(targets):
        raise ValueError("targets must be a non-empty unique list")
    for target in targets:
        load_target(target)
    return targets


KERNEL_BUILD_FIELDS = ("arch", "kernel.defconfig", "kernel.dtb")


def kernel_build_identity(target=DEFAULT) -> tuple:
    """Kernel build inputs a target descriptor pins.

    The kernel source commit and toolchain come from the run, not the
    descriptor, so equal identities mean one kernel build serves every target.
    """
    descriptor = load_target(target)
    return (descriptor["arch"], descriptor["kernel"]["defconfig"], descriptor["kernel"]["dtb"])


def require_shared_kernel(targets) -> None:
    """Refuse a target set that needs more than the one kernel a run compiles.

    build/build.sh compiles one image and the first target's DTB, then reuses
    both for every target in the set, so a differing field means later targets
    would be packaged with the wrong kernel.
    """
    identities = [(target, kernel_build_identity(target)) for target in targets]
    anchor_target, anchor = identities[0]
    conflicts = []
    for target, identity in identities[1:]:
        differing = [f"{field} ({anchor_value} vs {value})"
                     for field, anchor_value, value in zip(KERNEL_BUILD_FIELDS, anchor, identity)
                     if anchor_value != value]
        if differing:
            conflicts.append(f"{target} and {anchor_target} differ in " + ", ".join(differing))
    if conflicts:
        raise ValueError(f"target set spans different kernel builds: {'; '.join(conflicts)}; "
                         "one build run compiles one kernel")


RELEASE_TAG = re.compile(r"(?:radar-puffin|libreecho)-(?P<suffix>v\d+\.\d+\.\d+|(?:build|nightly)-[0-9a-f-]+)")


def release_suffix(tag):
    """The version or build id of a release tag, in either scheme (radar-puffin-* or libreecho-*)."""
    match = RELEASE_TAG.fullmatch(tag) if isinstance(tag, str) else None
    if match is None:
        raise ValueError("invalid combined release tag")
    return match.group("suffix")


def asset_prefix(tag, target=DEFAULT):
    # Assets are named from the slug and the version or build id, never from the
    # tag prefix, so an old tag and its product-neutral equivalent share assets.
    slug = load_target(target)["release_slug"]
    return "libreecho-" + slug + "-" + release_suffix(tag)


def target_from_product(product, override=None):
    if override is not None:
        load_target(override)
        return override
    matches = [t for t in KNOWN_TARGETS if product.upper() in load_target(t)["fastboot_products"]]
    if len(matches) != 1:
        raise ValueError("unknown boot-chain product; explicit --target required")
    return matches[0]


def contract_target(candidate, manifest):
    # Historical board-less Product candidates are Radar only. New candidates
    # must bind both the Platform manifest and the canonical descriptor digest.
    target = candidate.get("board", DEFAULT)
    load_target(target)
    board = manifest.get("board", manifest.get("device", DEFAULT))
    if board != target:
        raise ValueError("candidate and image manifest target mismatch")
    if "board" in candidate and candidate.get("target_descriptor_sha256") != descriptor_sha256(target):
        raise ValueError("candidate target descriptor digest mismatch")
    return target


def platform_target_args(tool, target, descriptor=None):
    load_target(target)
    result = subprocess.run([sys.executable, str(tool), "--help"], capture_output=True, text=True, timeout=30)
    if result.returncode:
        raise ValueError(f"Platform capability probe failed: {tool.name}")
    help_text = result.stdout + result.stderr
    if re.search(r"(?<![\w-])--target(?:[ =\n]|$)", help_text) is None:
        if target != DEFAULT:
            raise ValueError(f"Platform {tool.name} lacks --target support; multi-target build requires the coordinated Platform PR")
        return []
    args = ["--target", target]
    if descriptor is not None:
        if "--target-descriptor-sha256" not in help_text:
            raise ValueError(f"Platform {tool.name} lacks --target-descriptor-sha256 support")
        args += ["--target-descriptor-sha256", descriptor]
    return args


# Build families: one kernel build (one CI lane) per family. See release/build-families.json.

FAMILIES_PATH = ROOT / "release/build-families.json"
FAMILIES_SCHEMA = "libreecho-build-families-v1"
FAMILY_FIELDS = {"soc", "kernel_arch", "userspace_arch", "targets", "enabled"}
KERNEL_ARCH_NAMES = {"arm": "arm32", "arm64": "arm64"}


def check_families(families, descriptors):
    """Registry-wide rules: every known target is listed by exactly one family,
    and each descriptor's soc and arch agree with that family.  Membership
    lives only in the registry, so descriptors (and the image's recorded
    descriptor digest) do not change when families are added."""
    owner = {}
    for family, spec in families.items():
        for target in spec["targets"]:
            if target not in KNOWN_TARGETS:
                raise ValueError(f"build family {family} lists an unknown target")
            if target in owner:
                raise ValueError(f"target {target} is in two build families")
            owner[target] = family
    for target in KNOWN_TARGETS:
        if target not in owner:
            raise ValueError(f"target {target} is in no build family")
        check_descriptor_family(descriptors[target], families, target)


def check_descriptor_family(value, families, target):
    owners = [name for name, spec in families.items() if target in spec["targets"]]
    if len(owners) != 1:
        raise ValueError(f"{target}: must be listed by exactly one build family")
    family = owners[0]
    spec = families[family]
    # The descriptor's arch is its kernel architecture (arm32 or arm64); the
    # family's kernel_arch uses the build-system name (arm or arm64).
    if value.get("soc") != spec["soc"] or value.get("arch") != KERNEL_ARCH_NAMES.get(spec["kernel_arch"]):
        raise ValueError(f"{target}: soc or arch does not match build family {family}")


def load_families():
    if FAMILIES_PATH.is_symlink() or not FAMILIES_PATH.is_file():
        raise ValueError("build family registry is unavailable or unsafe")
    data = json.loads(FAMILIES_PATH.read_text())
    if not isinstance(data, dict) or set(data) != {"schema", "families"} or data["schema"] != FAMILIES_SCHEMA:
        raise ValueError("build family registry has an unexpected schema")
    families = data["families"]
    if not isinstance(families, dict) or not families:
        raise ValueError("build family registry has no families")
    for name, spec in families.items():
        if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", name):
            raise ValueError("build family id is malformed")
        if not isinstance(spec, dict) or set(spec) != FAMILY_FIELDS:
            raise ValueError(f"build family {name} fields must be {sorted(FAMILY_FIELDS)}")
        if not all(isinstance(spec[key], str) and spec[key] for key in ("soc", "kernel_arch", "userspace_arch")):
            raise ValueError(f"build family {name} has a malformed soc or arch")
        targets = spec["targets"]
        if not isinstance(targets, list) or not all(isinstance(t, str) for t in targets) or len(set(targets)) != len(targets):
            raise ValueError(f"build family {name} targets must be a unique list")
        if not isinstance(spec["enabled"], bool):
            raise ValueError(f"build family {name} enabled must be a boolean")
    descriptors = {}
    for target in KNOWN_TARGETS:
        path = ROOT / "release/targets" / (target + ".json")
        if path.is_symlink() or not path.is_file():
            raise ValueError("target descriptor is unavailable or unsafe")
        descriptors[target] = json.loads(path.read_text())
    check_families(families, descriptors)
    return families


def family_of(target="radar_puffin"):
    if target not in KNOWN_TARGETS:
        raise ValueError(f"unknown target: {target}")
    for name, spec in load_families().items():
        if target in spec["targets"]:
            return name
    raise ValueError(f"{target} is in no build family")


def targets_of(family):
    families = load_families()
    if family not in families:
        raise ValueError(f"unknown build family: {family}")
    return list(families[family]["targets"])


def families_for(targets):
    """Map a target selection to {family: [targets]}, in selection order."""
    result = {}
    for target in parse_targets(targets):
        result.setdefault(family_of(target), []).append(target)
    return result
