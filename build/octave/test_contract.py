import json
from pathlib import Path
import unittest
from check import check

HERE = Path(__file__).resolve().parent


class Octave(unittest.TestCase):
    def setUp(self):
        self.spec = json.loads((HERE / 'target.json').read_text())

    def test_no_release_or_alias(self):
        for field, value in [('publish', True), ('purpose', 'dev'), ('purpose', 'prd'),
                             ('installable', True), ('hardware_accepted', True),
                             ('target_id', 'lidar'), ('fastboot_product', 'LIDAR'), ('arch', 'arm32')]:
            with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                check(dict(self.spec, **{field: value}), Path.cwd())

    def test_pins(self):
        workflow = (HERE.parents[1] / '.github/workflows/octave-sandbox.yml').read_text()
        for key, name in [('linux', 'Linux'), ('platform', 'Platform'), ('ui', 'UI')]:
            self.assertIn('repository: aslater3/LibreEcho-' + name + '\n          ref: ' + self.spec['components'][key], workflow)
        self.assertIn('contents: read', workflow)
        self.assertNotIn('secrets.', workflow)
        self.assertNotIn('build-release.yml', workflow)
        del self.spec['components']['linux']
        with self.assertRaises(ValueError):
            check(self.spec, Path.cwd())


if __name__ == '__main__':
    unittest.main()
