#!/usr/bin/env python3
"""Compiles the multi-file OpenAPI spec into the command table the client ships: build_spec.py api/openapi.yaml out.json"""
import json
import pathlib
import sys

import yaml

METHODS = ('get', 'post', 'put', 'patch', 'delete')
cache = {}


def load(path):
    if path not in cache:
        cache[path] = yaml.safe_load(path.read_text(encoding='utf-8'))
    return cache[path]


def deref(node, path):
    """Follows $ref chains; returns the target and the file its own refs are relative to."""
    seen = set()
    while isinstance(node, dict) and '$ref' in node:
        ref = node['$ref']
        if (path, ref) in seen:
            raise ValueError(f'circular $ref {ref} in {path}')
        seen.add((path, ref))
        name, _, pointer = ref.partition('#')
        if name:
            path = (path.parent / name).resolve()
        node = load(path)
        for part in filter(None, pointer.split('/')):
            node = node[part.replace('~1', '/').replace('~0', '~')]
    return node, path


def schema_type(schema, path):
    schema, path = deref(schema or {}, path)
    if 'type' in schema:
        return schema['type']
    for part in schema.get('allOf', []):
        found = schema_type(part, path)
        if found:
            return found
    return None


def fields(schema, path, out):
    """Collects the writable properties of a request body, including composed schemas."""
    schema, path = deref(schema, path)
    for key in ('allOf', 'oneOf', 'anyOf'):
        for part in schema.get(key, []):
            fields(part, path, out)
    required = schema.get('required', []) if schema.get('type', 'object') == 'object' else []
    for name, prop in schema.get('properties', {}).items():
        resolved, _ = deref(prop, path)
        if resolved.get('readOnly') or prop.get('readOnly'):
            continue
        entry = out.setdefault(name, {})
        kind = schema_type(prop, path)
        if kind:
            entry['type'] = kind
        if resolved.get('enum'):
            entry['enum'] = resolved['enum']
    for name in required:
        if name in out:
            out[name]['required'] = True


def is_list(operation, path):
    response, path = deref(operation.get('responses', {}).get('200', {}), path)
    schema, path = deref(response.get('content', {}).get('application/json', {}).get('schema', {}), path)
    properties = schema.get('properties', {})
    return 'meta' in properties and schema_type(properties.get('data'), path) == 'array'


def compile_spec(root):
    root = pathlib.Path(root).resolve()
    spec = load(root)
    operations = []
    for url, item in spec['paths'].items():
        item, path = deref(item, root)
        for method in METHODS:
            if method not in item:
                continue
            operation = item[method]
            params = {}
            for raw in item.get('parameters', []) + operation.get('parameters', []):
                param, param_path = deref(raw, path)
                params[(param['in'], param['name'])] = {
                    'name': param['name'],
                    'in': param['in'],
                    'required': bool(param.get('required')),
                    'type': schema_type(param.get('schema'), param_path),
                }
            entry = {
                'method': method.upper(),
                'path': url,
                'summary': operation.get('summary', ''),
                'params': list(params.values()),
                'list': method == 'get' and is_list(operation, path),
            }
            body, body_path = deref(operation.get('requestBody', {}), path)
            schema = body.get('content', {}).get('application/json', {}).get('schema')
            if schema:
                entry['body'] = {}
                fields(schema, body_path, entry['body'])
            operations.append(entry)
    return {'version': spec['info']['version'], 'operations': operations}


if __name__ == '__main__':
    pathlib.Path(sys.argv[2]).write_text(json.dumps(compile_spec(sys.argv[1]), separators=(',', ':')), encoding='utf-8')
