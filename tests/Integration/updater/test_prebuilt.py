"""The prebuilt install path: digest pinning, tarball checks, argument rules and the manager guard."""
import hashlib
import io
import os
from pathlib import Path
import subprocess
import tarfile
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[3]
INSTALLER = (ROOT / 'install.sh').read_text()
MANAGER = (ROOT / 'bin' / 'ispconfig-rest').read_text()
FUNCTION = 'prepare_prebuilt_source() {' + INSTALLER.split('prepare_prebuilt_source() {', 1)[1].split('\n}\n', 1)[0] + '\n}\n'


class PrebuiltSourceTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.stage = self.root / 'stage'
        self.stage.mkdir()
        self.php = self.root / 'php-stub'
        self.php.write_text('#!/bin/bash\nprintf %s "$STUB_MINOR"\n')
        self.php.chmod(0o755)

    def tarball(self, members=None, manifest='tag=v1.5.0\ncommit=abc\nphp_minor=8.3\n'):
        path = self.root / 'release.tar.gz'
        with tarfile.open(path, 'w:gz') as archive:
            def add(name, data, kind=tarfile.REGTYPE, link=''):
                info = tarfile.TarInfo(name)
                info.type, info.linkname, info.size = kind, link, len(data) if kind == tarfile.REGTYPE else 0
                archive.addfile(info, io.BytesIO(data) if kind == tarfile.REGTYPE else None)
            if manifest is not None:
                add('./PREBUILT', manifest.encode())
            add('./artisan', b'<?php')
            for name, data, kind, link in members or []:
                add(name, data, kind, link)
        return path

    def run_function(self, path, digest=None, minor='8.3'):
        digest = digest or hashlib.sha256(path.read_bytes()).hexdigest()
        script = ('die() { echo "$*" >&2; exit 1; }\n' + FUNCTION +
                  'prepare_prebuilt_source\necho "tag=$PREBUILT_TAG file=$PREBUILT_FILE"\n')
        environment = dict(os.environ, PRIVILEGED_STAGE=str(self.stage), PHP_BIN=str(self.php), STUB_MINOR=minor,
                           PREBUILT=str(path), PREBUILT_SHA256=digest, PREBUILT_TAG='', PREBUILT_FILE='')
        return subprocess.run(['bash', '-euo', 'pipefail', '-c', script], env=environment, capture_output=True, text=True)

    def test_matching_digest_and_php_minor_extract_into_the_private_stage(self):
        result = self.run_function(self.tarball())
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('tag=v1.5.0', result.stdout)
        self.assertTrue((self.stage / 'app' / 'artisan').is_file())

    def test_a_different_digest_is_refused_before_anything_is_extracted(self):
        result = self.run_function(self.tarball(), digest='0' * 64)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('does not match', result.stderr)
        self.assertFalse((self.stage / 'app').exists())

    def test_a_tarball_built_for_another_php_minor_names_the_right_one(self):
        result = self.run_function(self.tarball(), minor='8.5')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('built for PHP 8.3', result.stderr)
        self.assertIn('php8.5 tarball', result.stderr)
        self.assertFalse((self.stage / 'app').exists())

    def test_a_missing_manifest_or_bad_tag_is_refused(self):
        for manifest in [None, 'tag=latest\nphp_minor=8.3\n']:
            with self.subTest(manifest=manifest):
                result = self.run_function(self.tarball(manifest=manifest))
                self.assertNotEqual(result.returncode, 0)
                self.assertFalse((self.stage / 'app').exists())

    def test_links_and_escaping_member_names_are_refused(self):
        cases = {
            'symlink': ([('./link', b'', tarfile.SYMTYPE, '/etc/passwd')], 'links or special files'),
            'hardlink': ([('./hard', b'', tarfile.LNKTYPE, './artisan')], 'links or special files'),
            'parent directory': ([('../escape', b'x', tarfile.REGTYPE, '')], 'unsafe member names'),
            'absolute path': ([('/tmp/escape', b'x', tarfile.REGTYPE, '')], 'unsafe member names'),
        }
        for name, (members, message) in cases.items():
            with self.subTest(case=name):
                result = self.run_function(self.tarball(members))
                self.assertNotEqual(result.returncode, 0, result.stdout)
                self.assertIn(message, result.stderr)
                self.assertFalse((self.stage / 'app').exists())


class PrebuiltArgumentTests(unittest.TestCase):
    def run_installer(self, *args):
        return subprocess.run(['bash', str(ROOT / 'install.sh'), *args], capture_output=True, text=True)

    def test_a_digest_is_required_and_must_be_a_sha256(self):
        for digest in [[], ['--prebuilt-sha256', 'abc'], ['--prebuilt-sha256', 'A' * 64]]:
            with self.subTest(digest=digest):
                result = self.run_installer('--prebuilt', '/tmp/release.tar.gz', *digest)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn('--prebuilt-sha256', result.stderr)

    def test_the_source_must_be_https_or_an_absolute_path(self):
        result = self.run_installer('--prebuilt', 'release.tar.gz', '--prebuilt-sha256', '0' * 64)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('https:// URL or an absolute path', result.stderr)

    def test_extensions_cannot_be_combined_with_a_prebuilt_install(self):
        result = self.run_installer('--prebuilt', '/tmp/release.tar.gz', '--prebuilt-sha256', '0' * 64,
                                    '--extension', 'hosting')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('--extension', result.stderr)


class PrebuiltManagerTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)

    def run_manager(self, state, *args):
        state_file = self.root / 'install.conf'
        state_file.write_text(state)
        script = self.root / 'manager.sh'
        script.write_text(MANAGER.replace('STATE_FILE="/etc/ispconfig-rest/install.conf"',
                                          'STATE_FILE="' + str(state_file) + '"'))
        return subprocess.run(['bash', str(script), *args], capture_output=True, text=True)

    def test_update_and_extension_commands_are_refused_on_a_prebuilt_install(self):
        state = 'INSTALL_DIR="/nonexistent"\nRUN_USER="nobody"\nPREBUILT_RELEASE="v1.5.0"\n'
        for command in ['update', 'extension:install', 'extension:update', 'extension:remove']:
            with self.subTest(command=command):
                result = self.run_manager(state, command)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn('prebuilt v1.5.0 tarball', result.stderr)

    def test_a_git_install_is_not_blocked_by_the_guard(self):
        state = 'INSTALL_DIR="/nonexistent"\nRUN_USER="nobody"\n'
        result = self.run_manager(state, 'update')
        self.assertNotIn('prebuilt', result.stderr)


if __name__ == '__main__':
    unittest.main()
