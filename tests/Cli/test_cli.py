import contextlib
import http.server
import io
import json
import os
import pathlib
import sys
import tempfile
import threading
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'cli'))

import build_spec  # noqa: E402
import ispconfig_rest_cli as cli  # noqa: E402

SPEC = build_spec.compile_spec(ROOT / 'api/openapi.yaml')
TABLE = cli.command_table(SPEC)


def request(*tokens, data=None):
    return cli.build_request(TABLE, list(tokens), data)


class Commands(unittest.TestCase):
    def test_every_operation_has_its_own_command(self):
        for (words, verb), operations in TABLE.items():
            counts = [len(cli.path_names(operation)) for operation in operations]
            self.assertEqual(len(counts), len(set(counts)), (words, verb))

    def test_every_command_resolves_to_its_own_path(self):
        for (words, verb), operations in TABLE.items():
            for operation in operations:
                ids = ['9'] * len(cli.path_names(operation))
                method, path, _, _ = request(*words, verb, *ids)
                expected = operation['path']
                for name in cli.path_names(operation):
                    expected = expected.replace('{' + name + '}', '9')
                self.assertEqual((method, path), (operation['method'], expected))

    def test_list_and_get(self):
        self.assertEqual(request('dns', 'soa', 'list', 'origin=a*', 'active=true')[:3],
                         ('GET', '/dns/soa', [('origin', 'a*'), ('active', '1')]))
        self.assertEqual(request('dns', 'soa', 'get', '7')[:2], ('GET', '/dns/soa/7'))

    def test_fields_are_typed_from_the_spec(self):
        _, _, _, body = request('dns', 'soa', 'update', '7', 'ttl=600', 'active=false', 'xfer:=null', 'ns=123')
        self.assertEqual(body, {'ttl': 600, 'active': False, 'xfer': None, 'ns': '123'})

    def test_data_is_overridden_by_fields(self):
        _, _, _, body = request('dns', 'soa', 'update', '7', 'ttl=600', data='{"ttl": 60, "ns": "a."}')
        self.assertEqual(body, {'ttl': 600, 'ns': 'a.'})

    def test_ids_cannot_leave_their_segment(self):
        self.assertEqual(request('dns', 'soa', 'delete', '../x?y')[1], '/dns/soa/..%2Fx%3Fy')

    def test_usage_errors(self):
        for tokens in (['dns', 'soa', 'get'], ['dns', 'soa', 'update', '7', 'ttl=abc'], ['nope', 'list']):
            with self.assertRaises(cli.Fail):
                request(*tokens)


class Tables(unittest.TestCase):
    def table(self, answer, fields=(), width=None):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            cli.print_table(answer, list(fields), width)
        return out.getvalue().splitlines(), err.getvalue()

    def test_list_drops_empty_and_system_columns(self):
        rows = [{'sys_userid': 1, 'origin': 'a.', 'id': 1, 'xfer': None, 'active': True}]
        out, err = self.table({'data': rows, 'meta': {'total': 3}})
        self.assertEqual(out, ['id  origin  active', '1   a.      yes'])
        self.assertIn('1 of 3 rows', err)

    def test_a_narrow_terminal_leaves_columns_out_and_says_so(self):
        out, err = self.table([{'id': 1, 'long': 'x' * 60}], width=20)
        self.assertEqual(out, ['id', '1'])
        self.assertIn('1 columns not shown', err)

    def test_chosen_fields_and_single_records(self):
        self.assertEqual(self.table([{'a': 1, 'b': 2}], fields=['b'])[0], ['b', '2'])
        self.assertEqual(self.table({'id': 7, 'tags': ['x', 'y']})[0], ['id    7', 'tags  x, y'])

    def test_control_characters_are_not_printed(self):
        self.assertNotIn('\x1b', ''.join(self.table({'name': 'a\x1b[2Jb'})[0]))


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, status, body=None, headers=()):
        self.send_response(status)
        for name, value in headers:
            self.send_header(name, value)
        if body is not None:
            self.send_header('Content-Type', 'application/json')
        self.end_headers()
        if body is not None:
            self.wfile.write(json.dumps(body).encode())

    def do_GET(self):
        self.server.seen.append((self.path, self.headers['X-API-Key']))
        if self.path.startswith('/api/v1/dns/soa?'):
            offset = int(self.path.rsplit('offset=', 1)[1])
            self.reply(200, {'data': [{'id': offset}], 'meta': {'total': 2}})
        elif self.path == '/api/v1/moved':
            self.reply(302, headers=[('Location', '/api/v1/elsewhere')])
        else:
            self.reply(404, {'title': 'Not Found'})

    def do_DELETE(self):
        self.server.seen.append((self.path, self.headers['X-API-Key']))
        self.reply(204, headers=[('X-Change-Set-Id', 'abc')])


class Http(unittest.TestCase):
    def setUp(self):
        self.server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.server.seen = []
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        self.home = pathlib.Path(home.name)
        patch = mock.patch.dict(os.environ, {
            'HOME': home.name,
            'ISPC_REST_URL': f'http://127.0.0.1:{self.server.server_port}',
            'ISPC_REST_KEY': 'secret',
        })
        patch.start()
        self.addCleanup(patch.stop)
        table = mock.patch.object(cli, 'load_spec', return_value=SPEC)
        table.start()
        self.addCleanup(table.stop)

    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def config(self, text, mode=0o600):
        path = self.home / 'config.ini'
        path.write_text(text)
        path.chmod(mode)
        return str(path)

    def test_all_pages(self):
        code, out, _ = self.run_cli('dns', 'soa', 'list', '--all', '--json')
        self.assertEqual((code, json.loads(out)['data']), (0, [{'id': 0}, {'id': 1}]))

    def test_delete_reports_the_change_set(self):
        self.assertEqual(self.run_cli('dns', 'soa', 'delete', '7'), (0, '', 'change set: abc\n'))

    def test_api_errors_exit_1(self):
        code, _, err = self.run_cli('api', 'GET', '/missing')
        self.assertEqual(code, 1)
        self.assertIn('Not Found', err)

    def test_redirects_are_not_followed(self):
        self.assertEqual(self.run_cli('api', 'GET', '/moved')[0], 1)
        self.assertEqual([path for path, _ in self.server.seen], ['/api/v1/moved'])

    def test_plain_http_to_a_remote_host_is_refused(self):
        with mock.patch.dict(os.environ, {'ISPC_REST_URL': 'http://panel.example.com'}):
            code, _, err = self.run_cli('dns', 'soa', 'get', '7')
        self.assertEqual(code, 2)
        self.assertIn('https', err)

    def test_a_readable_key_file_is_refused(self):
        path = self.config('[default]\nurl = https://panel.example.com\nkey = k\n', 0o644)
        code, _, err = self.run_cli('dns', 'soa', 'get', '7', '--config', path)
        self.assertEqual(code, 2)
        self.assertIn('chmod 600', err)

    def test_an_explicit_profile_ignores_the_environment(self):
        url = f'http://localhost:{self.server.server_port}'
        path = self.config(f'[other]\nurl = {url}\nkey = from-profile\n')
        self.run_cli('dns', 'soa', 'delete', '7', '--config', path, '--profile', 'other')
        self.assertEqual(self.server.seen[-1][1], 'from-profile')


if __name__ == '__main__':
    unittest.main()
