"""Remote client for the ISPConfig REST API; the commands come from the OpenAPI spec."""
import configparser
import ipaddress
import json
import os
import pathlib
import shutil
import ssl
import stat
import sys
import urllib.error
import urllib.parse
import urllib.request

PROG = 'ispcli'
VERBS = {'POST': 'create', 'PUT': 'update', 'PATCH': 'patch', 'DELETE': 'delete'}
USAGE = f"""usage: {PROG} <group> <resource...> <verb> [id...] [name=value...] [options]
       {PROG} api <METHOD> <path> [name=value...]

  name=value     query parameter on get/delete, body field otherwise (typed from the spec)
  name:=JSON     body field or parameter given as JSON (arrays, objects, null)
  --data SRC     whole body: JSON text, @file or - for stdin
  --all          fetch every page of a list
  --json         print the answer as JSON instead of a table
  --fields A,B   table columns (or rows of a single record)
  --profile NAME section of the config file (default: default)
  --config FILE  config file (default: ~/.config/{PROG}/config.ini)
  --help         describe a group or a command
  --version

Connection: url, key and optional cafile in the config file, or ISPC_REST_URL,
ISPC_REST_KEY and ISPC_REST_CAFILE. The key is never taken from the command line.
"""


class Fail(Exception):
    def __init__(self, message, code=2):
        super().__init__(message)
        self.code = code


def load_spec():
    path = pathlib.Path(__file__).resolve().parent / 'api.json'
    try:
        return json.loads(path.read_text(encoding='utf-8'))
    except OSError as error:
        raise Fail(f'cannot read the command table {path}: {error.strerror}')


def command_table(spec):
    table = {}
    for operation in spec['operations']:
        words = tuple(part for part in operation['path'].split('/') if part and not part.startswith('{'))
        verb = VERBS.get(operation['method']) or ('list' if operation['list'] else 'get')
        table.setdefault((words, verb), []).append(operation)
    return table


def path_names(operation):
    return [part[1:-1] for part in operation['path'].split('/') if part.startswith('{')]


def usage_line(words, verb, operation):
    ids = [f'<{name}>' for name in path_names(operation)]
    return ' '.join([PROG, *words, verb, *ids])


def describe(table, tokens):
    words = tuple(token for token in tokens if not token.startswith('-'))
    exact = [(key, operation) for key, operations in table.items() for operation in operations
             if key[0] + (key[1],) == words]
    if exact:
        for (command, verb), operation in exact:
            print(f"{usage_line(command, verb, operation)}\n  {operation['summary']}")
            query = [param['name'] for param in operation['params'] if param['in'] == 'query']
            if query:
                print('  parameters: ' + ', '.join(query))
            for name, field in sorted(operation.get('body', {}).items()):
                notes = [field.get('type') or 'any']
                if field.get('required'):
                    notes.append('required')
                if field.get('enum'):
                    notes.append('one of ' + '|'.join(map(str, field['enum'])))
                print(f"  field {name} ({', '.join(notes)})")
        return
    matches = sorted((key[0] + (key[1],), operation['summary']) for key, operations in table.items()
                     for operation in operations if key[0][:len(words)] == words)
    if not matches:
        raise Fail('unknown command: ' + ' '.join(words))
    if not words:
        print(USAGE)
        print('groups: ' + ', '.join(sorted({command[0] for command, _ in matches})))
        return
    for command, summary in matches:
        print(f"{' '.join(command):<48} {summary}")


def cell(value):
    if value is None or value == '' or value == []:
        return '-'
    if isinstance(value, bool):
        return 'yes' if value else 'no'
    if isinstance(value, list) and not any(isinstance(item, (dict, list)) for item in value):
        value = ', '.join(map(str, value))
    elif isinstance(value, (dict, list)):
        value = json.dumps(value, ensure_ascii=False)
    # server data must not be able to drive the terminal
    return ''.join(char if char.isprintable() else ' ' for char in str(value))


def clip(text, limit):
    return text if limit is None or len(text) <= limit else text[:limit - 3] + '...'


def layout(rows, limit):
    widths = [max(len(clip(row[index], limit)) for row in rows) for index in range(len(rows[0]))]
    return ['  '.join(clip(text, limit).ljust(width) for text, width in zip(row, widths)).rstrip() for row in rows]


def table_columns(records, width):
    """Picks the columns that carry something and fit the terminal; returns them and the number left out."""
    names = list(dict.fromkeys(name for record in records for name in record))
    useful = [name for name in names
              if not name.startswith('sys_') and any(cell(record.get(name)) != '-' for record in records)]
    useful.sort(key=lambda name: name != 'id')
    if width is None:
        return useful, len(names) - len(useful)
    chosen, used = [], 0
    for name in useful:
        size = max(len(clip(cell(value), 40)) for value in [name] + [record.get(name) for record in records])
        if chosen and used + size + 2 > width:
            break
        chosen.append(name)
        used += size + 2
    return chosen, len(names) - len(chosen)


def print_table(answer, fields, width):
    """width is None when the output is not a terminal: nothing is cut or left out to fit."""
    listing = isinstance(answer, dict) and isinstance(answer.get('data'), list) and 'meta' in answer
    records = answer['data'] if listing else answer
    limit = None if width is None else 40
    if isinstance(records, dict):
        names = fields or list(records)
        for line in layout([[name, cell(records.get(name))] for name in names] or [['-', '-']], None):
            print(line)
        return
    if not isinstance(records, list) or not all(isinstance(record, dict) for record in records):
        print(json.dumps(answer, indent=2, ensure_ascii=False))
        return
    if not records:
        print('no results', file=sys.stderr)
        return
    columns, hidden = (fields, 0) if fields else table_columns(records, width)
    for line in layout([columns] + [[cell(record.get(name)) for name in columns] for record in records], limit):
        print(line)
    total = answer['meta'].get('total', len(records)) if listing else len(records)
    if total > len(records):
        print(f'{len(records)} of {total} rows; use --all for the rest', file=sys.stderr)
    if hidden and width is not None:
        print(f'{hidden} columns not shown; use --fields or --json', file=sys.stderr)


def show(answer, options):
    if options['json']:
        print(json.dumps(answer, indent=2, ensure_ascii=False))
        return
    fields = [name for name in (options['fields'] or '').split(',') if name]
    print_table(answer, fields, shutil.get_terminal_size().columns if sys.stdout.isatty() else None)


def parse_args(argv):
    options = {'all': False, 'json': False, 'help': False, 'data': None, 'fields': None, 'profile': None,
               'config': None}
    tokens = []
    position = 0
    while position < len(argv):
        token = argv[position]
        name, equals, value = token.partition('=')
        if name in ('--data', '--fields', '--profile', '--config'):
            if not equals:
                position += 1
                if position >= len(argv):
                    raise Fail(f'{name} needs a value')
                value = argv[position]
            options[name[2:]] = value
        elif token in ('--all', '--json', '--help', '-h'):
            options['help' if token == '-h' else token[2:]] = True
        elif token.startswith('--'):
            raise Fail(f'unknown option {name}')
        else:
            tokens.append(token)
        position += 1
    return options, tokens


def find_command(table, tokens):
    for index in range(len(tokens) - 1, -1, -1):
        key = (tuple(tokens[:index]), tokens[index])
        if key in table:
            return key, tokens[index + 1:]
    raise Fail(f"unknown command: {' '.join(tokens)} (try {PROG} --help)")


def split_args(args):
    positional, assignments = [], []
    for token in args:
        name, equals, value = token.partition('=')
        if not equals:
            positional.append(token)
        elif name.endswith(':'):
            try:
                assignments.append((name[:-1], json.loads(value), True))
            except ValueError:
                raise Fail(f'{name}= needs valid JSON')
        else:
            assignments.append((name, value, False))
    return positional, assignments


def typed(name, value, kind):
    try:
        if kind == 'integer':
            return int(value)
        if kind == 'number':
            return float(value)
    except ValueError:
        raise Fail(f'{name} must be a {kind}')
    if kind == 'boolean':
        if value.lower() not in ('true', 'false', '1', '0'):
            raise Fail(f'{name} must be true or false')
        return value.lower() in ('true', '1')
    if kind in ('array', 'object'):
        raise Fail(f'{name} is an {kind}; pass it as {name}:=JSON')
    return value


def query_value(value):
    if isinstance(value, bool):
        return '1' if value else '0'
    return value if isinstance(value, str) else json.dumps(value)


def read_data(source):
    try:
        if source == '-':
            text = sys.stdin.read()
        elif source.startswith('@'):
            text = pathlib.Path(source[1:]).read_text(encoding='utf-8')
        else:
            text = source
        data = json.loads(text)
    except (OSError, ValueError) as error:
        raise Fail(f'--data: {error}')
    if not isinstance(data, dict):
        raise Fail('--data must be a JSON object')
    return data


def build_request(table, tokens, data):
    """Returns method, path, query pairs and body (None when the request has none)."""
    if tokens[0] == 'api':
        if len(tokens) < 3 or not tokens[2].startswith('/'):
            raise Fail('usage: api <METHOD> </path> [name=value...]')
        method, path = tokens[1].upper(), tokens[2]
        positional, assignments = split_args(tokens[3:])
        if positional:
            raise Fail('unexpected argument: ' + positional[0])
        operation = {'params': []}
        reads = method in ('GET', 'DELETE')
    else:
        (words, verb), rest = find_command(table, tokens)
        positional, assignments = split_args(rest)
        operations = table[(words, verb)]
        operation = next((item for item in operations if len(path_names(item)) == len(positional)), None)
        if operation is None:
            raise Fail('usage: ' + ' or '.join(usage_line(words, verb, item) for item in operations))
        method, path = operation['method'], operation['path']
        for name, value in zip(path_names(operation), positional):
            path = path.replace('{' + name + '}', urllib.parse.quote(value, safe=''))
        reads = method in ('GET', 'DELETE')

    declared = {param['name']: param.get('type') for param in operation['params'] if param['in'] == 'query'}
    fields = operation.get('body', {})
    query, body = [], {}
    for name, value, raw in assignments:
        if reads or (name in declared and name not in fields):
            if not raw and declared.get(name) == 'boolean':
                value = typed(name, value, 'boolean')
            query.append((name, query_value(value)))
        else:
            body[name] = value if raw else typed(name, value, fields.get(name, {}).get('type'))
    if data is not None:
        if reads:
            raise Fail(f'{method} takes no body')
        body = {**read_data(data), **body}
    return method, path, query, None if reads or (not body and data is None and 'body' not in operation) else body


def load_connection(options, environ):
    explicit = options['config'] or options['profile']
    profile = options['profile'] or 'default'
    path = pathlib.Path(options['config'] or pathlib.Path.home() / '.config' / PROG / 'config.ini')
    section = {}
    if path.exists():
        parser = configparser.ConfigParser(interpolation=None)
        try:
            parser.read_string(path.read_text(encoding='utf-8'))
        except (OSError, configparser.Error) as error:
            raise Fail(f'cannot read {path}: {type(error).__name__}')
        if parser.has_section(profile):
            section = dict(parser[profile])
        elif options['profile']:
            raise Fail(f'no [{profile}] section in {path}')
        if section.get('key') and stat.S_IMODE(path.stat().st_mode) & 0o077:
            raise Fail(f'{path} holds a key and is readable by others; run: chmod 600 {path}')
    elif explicit:
        raise Fail(f'{path} does not exist')
    values = {}
    for name in ('url', 'key', 'cafile'):
        # an explicitly chosen profile must not be redirected by a leftover environment variable
        env = None if explicit else environ.get('ISPC_REST_' + name.upper())
        values[name] = env or section.get(name)
    if not values['url'] or not values['key']:
        raise Fail(f'set url and key in {path} or ISPC_REST_URL and ISPC_REST_KEY')
    check_url(values['url'])
    return values


def check_url(url):
    parts = urllib.parse.urlsplit(url)
    host = parts.hostname or ''
    try:
        loopback = ipaddress.ip_address(host).is_loopback
    except ValueError:
        loopback = host == 'localhost'
    if parts.scheme != 'https' and not (parts.scheme == 'http' and loopback):
        raise Fail('the url must use https (plain http only for localhost, e.g. through an SSH tunnel)')


class NoRedirect(urllib.request.HTTPRedirectHandler):
    # following one would send the API key to wherever the server points
    def redirect_request(self, *args, **kwargs):
        return None


def send(connection, method, path, query, body):
    url = connection['url'].rstrip('/') + '/api/v1' + path
    if query:
        url += '?' + urllib.parse.urlencode(query)
    headers = {'X-API-Key': connection['key'], 'Accept': 'application/json', 'User-Agent': PROG}
    payload = None
    if body is not None:
        payload = json.dumps(body).encode()
        headers['Content-Type'] = 'application/json'
    try:
        context = ssl.create_default_context(cafile=connection['cafile'])
        opener = urllib.request.build_opener(NoRedirect, urllib.request.HTTPSHandler(context=context))
        with opener.open(urllib.request.Request(url, payload, headers, method=method), timeout=120) as response:
            return response.read(), response.headers
    except urllib.error.HTTPError as error:
        detail = error.read().decode(errors='replace').strip()
        raise Fail(f'HTTP {error.code} {error.reason}\n{detail}', 1)
    except (urllib.error.URLError, OSError, ValueError) as error:
        raise Fail(f"request to {connection['url']} failed: {getattr(error, 'reason', error)}", 1)


def decode(content):
    try:
        return json.loads(content)
    except ValueError:
        raise Fail('the server did not answer with JSON; check the url', 1)


def fetch_all(connection, path, query):
    query = [(name, value) for name, value in query if name not in ('limit', 'offset')]
    rows = []
    while True:
        page = decode(send(connection, 'GET', path, query + [('limit', 100), ('offset', len(rows))], None)[0])
        rows += page['data']
        if not page['data'] or len(rows) >= page['meta']['total']:
            return {'data': rows, 'meta': {'total': len(rows)}}


def run(argv):
    options, tokens = parse_args(argv)
    spec = load_spec()
    table = command_table(spec)
    if options['help'] or not tokens:
        describe(table, tokens)
        return
    method, path, query, body = build_request(table, tokens, options['data'])
    connection = load_connection(options, os.environ)
    if options['all']:
        if method != 'GET':
            raise Fail('--all only applies to lists')
        show(fetch_all(connection, path, query), options)
        return
    content, headers = send(connection, method, path, query, body)
    if headers.get('X-Change-Set-Id'):
        print('change set: ' + headers['X-Change-Set-Id'], file=sys.stderr)
    if not content:
        return
    if 'json' in headers.get('Content-Type', ''):
        show(decode(content), options)
    else:
        sys.stdout.buffer.write(content)


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    try:
        # --version is not in the option table, so it is answered before parsing
        if argv == ['--version']:
            print(f"{PROG} {load_spec()['version']}")
        else:
            run(argv)
    except Fail as error:
        print(f'{PROG}: {error}', file=sys.stderr)
        return error.code
    except BrokenPipeError:
        return 1
    except KeyboardInterrupt:
        return 130
    return 0
