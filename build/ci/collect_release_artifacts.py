"""Join family artifacts into one fail-closed, product-wide release request.

Download with merge-multiple=false: same-named runs from different families
must never overwrite each other. This only normalizes local CI downloads.
"""
import argparse
import hashlib
import json
import shutil
from pathlib import Path
from target_registry import DEFAULT, families_for, parse_targets
from combined_release import discover_runs


def collect(root, artifact_name):
    families = {}
    common = None
    requests = []
    selected = []
    for directory in sorted(root.iterdir()):
        if directory.is_symlink() or not directory.is_dir():
            raise ValueError('expected isolated family artifact directories')
        paths = list(directory.rglob('release-request.json'))
        if len(paths) != 1 or paths[0].is_symlink() or paths[0].stat().st_size > 8192:
            raise ValueError('expected one bounded family release request')
        request = json.loads(paths[0].read_text())
        targets = parse_targets(request.get('targets', [DEFAULT]))
        grouping = families_for(targets)
        if len(grouping) != 1:
            raise ValueError('artifact spans build families')
        family = next(iter(grouping))
        suffix = '' if family == 'mt8163-arm32' else '-' + family
        if directory.name != artifact_name + suffix or family in families:
            raise ValueError('unexpected or duplicate family artifact')
        if set(discover_runs(directory)) != set(targets):
            raise ValueError('family request differs from candidate set')
        metadata = {k: v for k, v in request.items() if k != 'targets'}
        if common is not None and metadata != common:
            raise ValueError('family release requests disagree')
        common = metadata
        families[family] = targets
        selected.extend(targets)
        requests.append(paths[0])
    if not requests or common is None:
        raise ValueError('no verified family artifacts')
    parse_targets(selected)
    if set(parse_targets(common.get('requested_targets', selected))) != set(selected):
        raise ValueError('missing requested build family')
    builders = sorted(root.rglob('twrp-builder/build_install_bundle.py'))
    def closure(builder):
        paths = list(builder.parent.rglob('*')) + list(builder.parent.parent.glob('*.py'))
        if any(p.is_symlink() for p in paths):
            raise ValueError('unsafe recovery builder')
        return {str(p.relative_to(builder.parent.parent)): hashlib.sha256(p.read_bytes()).hexdigest()
                for p in paths if p.is_file() and '__pycache__' not in p.parts}
    if builders and any(closure(other) != closure(builders[0]) for other in builders[1:]):
        raise ValueError('family recovery builders disagree')
    # All validation precedes mutation. The canonical request is consumed by
    # routing and both preparers; candidates stay in isolated family folders.
    result = dict(common, targets=sorted(selected, key=lambda t: (t != DEFAULT, t)))
    for builder in builders[1:]:
        shutil.rmtree(builder.parent)
    for path in requests:
        path.unlink()
    runs = discover_runs(root)
    destination = next(iter(runs.values())) if len(runs) == 1 else root
    (destination / 'release-request.json').write_text(json.dumps(result, sort_keys=True) + '\n')
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--artifact-name', required=True)
    args = parser.parse_args()
    collect(args.root, args.artifact_name)
