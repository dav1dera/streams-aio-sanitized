"""Network-free tests of the exact public image path and GUI handoff."""
import importlib.util
import io
import json
from pathlib import Path
import subprocess
import tarfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('compat', ROOT/'scripts/check-recovery-compatibility.py')
compat = importlib.util.module_from_spec(spec)
spec.loader.exec_module(compat)
IMAGE = 'jc21/nginx-proxy-manager@sha256:' + 'a' * 64
CID = '1' * 64


def package(version, name='package.json'):
    data = json.dumps({'version': version}).encode()
    output = io.BytesIO()
    with tarfile.open(fileobj=output, mode='w') as archive:
        info = tarfile.TarInfo(name)
        info.size = len(data)
        archive.addfile(info, io.BytesIO(data))
    return output.getvalue()


class Compatibility(unittest.TestCase):
    def test_read_only_probe(self):
        for version in ('2.16.0', '2.17.1', '9.0.0'):
            with patch.object(compat, 'docker', side_effect=[
                    b'', CID.encode(), package(version), b'']) as run:
                self.assertEqual(compat.image_version(IMAGE), version)
                self.assertEqual([call.args[0] for call in run.call_args_list],
                                 ['pull', 'create', 'cp', 'rm'])
                self.assertIn('--network=none', run.call_args_list[1].args)
                self.assertEqual(run.call_args_list[2].args, ('cp', CID + ':/app/package.json', '-'))
                self.assertEqual(run.call_args_list[3].args, ('rm', '--volumes', CID))

    def test_bad_image_or_invalid_archive(self):
        with patch.object(compat, 'docker') as run:
            for image in ('jc21/nginx-proxy-manager:latest', 'demo@sha256:'+'1'*64):
                with self.assertRaisesRegex(ValueError, 'NPM_PIN_INVALID'):
                    compat.image_version(image)
            run.assert_not_called()
        for data in (package('not-a-version'), package('2.16.0', '../package.json')):
            with patch.object(compat, 'docker', side_effect=[b'', CID.encode(), data, b'']) as run:
                with self.assertRaises(ValueError):
                    compat.image_version(IMAGE)
                run.assert_called_with('rm', '--volumes', CID)

    def test_registry_outage_is_not_a_compatibility_pass(self):
        with patch.object(compat, 'docker', side_effect=subprocess.TimeoutExpired('pull', 1)) as run, \
             patch.object(compat.time, 'sleep'):
            with self.assertRaisesRegex(RuntimeError, 'NPM_IMAGE_UNAVAILABLE'):
                compat.image_version(IMAGE)
            self.assertEqual(run.call_count, 3)

    def test_unknown_version_fails_real_helper(self):
        result = subprocess.run(['node', '--experimental-vm-modules',
                                 str(ROOT/'tests/check_npm_helper.mjs'), '9.0.0'],
                                capture_output=True, timeout=30)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(b'NPM_HTTPS_VERIFIER PASS', result.stdout)
        self.assertNotIn(b'NPM_VERSION_GUARDS PASS', result.stdout)

    def test_required_env_files_and_private_targets(self):
        for path, error in (('data/test/missing.env', 'PUBLIC_ENV_MISSING'),
                            ('.secrets/unmapped-fixture.env', 'PRIVATE_ENV_MAPPING_MISSING'),
                            ('../file.env', 'UNSAFE_CONFIGURATION_PATH')):
            with self.subTest(path=path), self.assertRaisesRegex(ValueError, error):
                compat.check_inputs(ROOT, {'test': {'env_file': [path]}})
        compat.check_inputs(ROOT, {'test': {'env_file': [
            './.secrets/comet.env', {'path': 'missing.env', 'required': False}]}})

    def test_real_dependency_graph_and_pinned_gui(self):
        gui = ROOT / '.recovery-gui'
        if not gui.is_dir():
            gui = ROOT.parent / 'gui'
        if not gui.is_dir():
            self.skipTest('GUI checkout required')
        lock = json.loads((ROOT/'config/image-lock.json').read_bytes())
        self.assertEqual(compat.check_model(ROOT, gui), lock['npm']['image'])
        # Test both sides of the actual public helper/GUI source-hash boundary.
        compat.verify(gui, '2.17.1')


if __name__ == '__main__':
    unittest.main()
