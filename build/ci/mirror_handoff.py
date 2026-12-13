"""Build a read-only mirror handoff from the verified GitHub release assets.

This manifest is a CI artifact, not a release asset or signing authority. The
mirror owner must separately verify GitHub's inventory and deploy pointer-route
support; generating this file neither syncs R2 nor advances a channel.
"""
import argparse
import hashlib
import json
from pathlib import Path
from combined_publisher import checksum_members
from release_completeness import check_assets
from target_registry import asset_prefix, load_target, parse_targets, release_suffix


def handoff(root, tag):
    suffix = release_suffix(tag)
    channel = 'stable' if suffix.startswith('v') else 'dev'
    builds = [json.loads(p.read_text()) for p in root.glob('*-build.json')]
    targets = parse_targets([b['board'] for b in builds])
    records = []
    for target in targets:
        prefix = asset_prefix(tag, target)
        build = json.loads((root / (prefix + '-build.json')).read_text())
        if build.get('channel') != channel or build.get('signed') is not True:
            raise ValueError('mirror handoff requires signed channel-matched assets')
        checksum_members(root, root / (prefix + '-SHA256SUMS'))
        check_assets(root, target=target)
        ota = prefix + '.ota.tar'
        if channel == 'stable':
            alias = root / ('libreecho-' + load_target(target)['release_slug'] + '-stable.ota.tar')
            if alias.is_symlink() or alias.read_bytes() != (root / ota).read_bytes():
                raise ValueError('stable discovery alias differs from signed OTA')
        records.append(dict(board=target, prefix=prefix, ota=ota,
            discovery=(dict(tag=load_target(target)['release_slug'] + '-dev-channel',
                            asset='release-pointer-v3.txt',
                            content=tag + '\n' + hashlib.sha256((root / ota).read_bytes()).hexdigest() + '\n')
                       if channel == 'dev' else dict(path='latest/download',
                            asset='libreecho-' + load_target(target)['release_slug'] + '-stable.ota.tar'))))
    assets = []
    for path in sorted(root.iterdir()):
        if path.is_symlink() or not path.is_file():
            raise ValueError('unsafe mirror handoff asset')
        assets.append(dict(name=path.name, size=path.stat().st_size,
            sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
            url=f'https://github.com/aslater3/LibreEcho/releases/download/{tag}/{path.name}'))
    return dict(schema='libreecho-mirror-handoff-v1', repository='aslater3/LibreEcho',
                release=tag, channel=channel, status='PREPARED_NOT_SYNCED',
                targets=records, assets=assets)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--assets', type=Path, required=True)
    parser.add_argument('--tag', required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    data = handoff(args.assets, args.tag)
    args.output.write_text(json.dumps(data, indent=2, sort_keys=True) + '\n')
