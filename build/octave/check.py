"""Pre/post-flight for OCTAVE compile-only CI; deliberately outside OTA targets."""
import json
from pathlib import Path
import re
import subprocess


def check(target, root):
    expected = dict(target_id='octave', fastboot_product='OCTAVE', soc='mt8167',
                    arch='arm64', hw_profile='octave-prq@1', purpose='sandbox',
                    hardware_accepted=False, publish=False, installable=False)
    pins = target.get('components', {})
    if set(pins) != {'linux', 'ui', 'platform'} or json.dumps(target, sort_keys=True) != json.dumps(dict(expected, components=pins), sort_keys=True):
        raise ValueError('not the OCTAVE diagnostic sandbox')
    for name, commit in pins.items():
        def git(*args):
            return subprocess.check_output(['git', '-C', root / name, *args], text=True, timeout=30).strip()
        if not re.fullmatch('[0-9a-f]{40}', commit) or git('rev-parse', 'HEAD') != commit or git('status', '--porcelain'):
            raise ValueError(f'{name}: unexpected revision or dirty checkout')
        print(name, commit)


if __name__ == '__main__':
    check(json.loads(Path(__file__).with_name('target.json').read_text()), Path.cwd())
