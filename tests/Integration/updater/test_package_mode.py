"""The manager on a .deb install: no Git commands, apt for updates, and the migrate command."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[3]
MANAGER = (ROOT / 'bin' / 'ispconfig-rest').read_text()


class PackageModeTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.tree = self.root / 'share'
        self.tree.mkdir()
        (self.tree / 'VERSION').write_text('1.5.0-fork.8\n')
        self.bin = self.root / 'bin'
        self.bin.mkdir()
        self.out = self.root / 'php.out'
        self.scratch = self.root / 'tmp'
        self.scratch.mkdir()
        self.stub('runuser', '#!/bin/sh\nshift 3\nexec "$@"\n')
        self.stub('php', '#!/bin/bash\n'
                         '[ "$1" = -r ] && exit 0\n'
                         '{ printf "args=%s\\n" "$*"; printf "user=%s\\npass=%s\\nlog=%s\\ncache=%s\\ncwd=%s\\n" '
                         '"$DB_USERNAME" "$DB_PASSWORD" "$LOG_CHANNEL" "$APP_PACKAGES_CACHE" "$PWD"; } > "$OUT"\n'
                         'exit "${STUB_EXIT:-0}"\n')
        self.environment = dict(os.environ, PATH=str(self.bin) + ':' + os.environ['PATH'], OUT=str(self.out),
                                TMPDIR=str(self.scratch))

    def stub(self, name, text):
        path = self.bin / name
        path.write_text(text)
        path.chmod(0o755)

    def manager(self, packaged=True, state=None):
        """A copy of the manager aimed at the temporary tree, with the root checks replaced for a non-root test run."""
        if packaged:
            (self.tree / 'PACKAGED').write_text('deb\n')
        state_file = self.root / 'install.conf'
        if state is not None:
            state_file.write_text(state)
        text = (MANAGER
                .replace('STATE_FILE="/etc/ispconfig-rest/install.conf"', 'STATE_FILE="' + str(state_file) + '"')
                .replace('PACKAGE_DIR="/usr/share/ispconfig-rest"', 'PACKAGE_DIR="' + str(self.tree) + '"')
                .replace('[ "$(stat -c %u "$INSTALL_DIR/PACKAGED")" = 0 ]', '[ "$(stat -c %u "$INSTALL_DIR/PACKAGED")" = "$(id -u)" ]')
                .replace('need_root(){ [ "$(id -u)" = "0" ] || die "This command must run as root (use sudo)."; }', 'need_root(){ :; }'))
        path = self.root / 'manager.sh'
        path.write_text(text)
        return path

    def run_manager(self, path, *args, **environment):
        return subprocess.run(['bash', str(path), *args], env=dict(self.environment, **environment),
                              capture_output=True, text=True)

    def test_a_package_install_needs_no_state_file_and_reports_its_version_without_git(self):
        result = self.run_manager(self.manager(), 'version')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), 'ISPConfig REST API 1.5.0-fork.8 (package)')

    def test_update_extensions_and_uninstall_point_to_apt(self):
        path = self.manager()
        for command in ['update', 'extension:install', 'extension:update', 'extension:remove', 'uninstall']:
            with self.subTest(command=command):
                result = self.run_manager(path, command)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn('apt-get', result.stderr)

    def test_without_the_marker_or_a_state_file_the_manager_is_not_installed(self):
        result = self.run_manager(self.manager(packaged=False), 'version')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Not installed', result.stderr)

    def test_a_marker_owned_by_someone_else_does_not_switch_modes(self):
        text = self.manager().read_text().replace('"$(stat -c %u "$INSTALL_DIR/PACKAGED")" = "$(id -u)"', '"$(stat -c %u "$INSTALL_DIR/PACKAGED")" = 0')
        path = self.root / 'strict.sh'
        path.write_text(text)
        state = 'INSTALL_DIR="' + str(self.tree) + '"\nRUN_USER="nobody"\n'
        (self.root / 'install.conf').write_text(state)
        result = self.run_manager(path, 'version')
        self.assertNotIn('(package)', result.stdout)

    def test_migrate_runs_artisan_with_the_login_from_the_environment_and_leaves_nothing_behind(self):
        result = self.run_manager(self.manager(), 'migrate', '--check', STUB_EXIT='2',
                                  ISPC_REST_DB_ADMIN_USER='ddl-admin', ISPC_REST_DB_ADMIN_PASS='s3cret-value')
        self.assertEqual(result.returncode, 2, result.stderr)
        seen = dict(line.split('=', 1) for line in self.out.read_text().splitlines())
        self.assertEqual(seen['args'], 'artisan ispconfig:migrate --check')
        self.assertEqual((seen['user'], seen['pass']), ('ddl-admin', 's3cret-value'))
        self.assertEqual(seen['log'], 'stderr')
        self.assertTrue(seen['cache'].startswith(str(self.scratch)), seen['cache'])
        self.assertEqual(seen['cwd'], str(self.tree))
        self.assertNotIn('s3cret-value', seen['args'])
        self.assertEqual(list(self.scratch.iterdir()), [], 'the private cache directory was not removed')

    def test_migrate_refuses_a_bad_login_name(self):
        result = self.run_manager(self.manager(), 'migrate', ISPC_REST_DB_ADMIN_USER='root; reboot')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Invalid ISPC_REST_DB_ADMIN_USER', result.stderr)
        self.assertFalse(self.out.exists())

    def test_configure_is_for_package_installs_only(self):
        state = 'INSTALL_DIR="' + str(self.tree) + '"\nRUN_USER="nobody"\n'
        result = self.run_manager(self.manager(packaged=False, state=state), 'configure')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('install.sh', result.stderr)

    def test_migrate_is_for_package_installs_only(self):
        state = 'INSTALL_DIR="' + str(self.tree) + '"\nRUN_USER="nobody"\n'
        result = self.run_manager(self.manager(packaged=False, state=state), 'migrate')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("'ispconfig-rest update'", result.stderr)


if __name__ == '__main__':
    unittest.main()
