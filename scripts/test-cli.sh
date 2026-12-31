#!/usr/bin/env bash
#
# Installs the built client in clean containers and runs one request through it.
#
#   scripts/test-cli.sh [output dir of build-cli.sh]      (default: dist)
set -euo pipefail

out="$(cd "${1:-dist}" && pwd)"
shopt -s nullglob
debs=("$out"/ispconfig-rest-cli_*_all.deb)
wheels=("$out"/pypi/*.whl)
sdists=("$out"/pypi/*.tar.gz)
[ "${#debs[@]}" -eq 1 ] && [ "${#wheels[@]}" -eq 1 ] && [ "${#sdists[@]}" -eq 1 ] || { echo "expected one deb, wheel and sdist in $out" >&2; exit 1; }

labels=(--label local.repo=non7top/ispconfig-rest --label "local.purpose=check the ispconfig-rest client" --label local.lifecycle=disposable)

check='
fail() { echo "FAIL: $*" >&2; exit 1; }
ispconfig-rest-cli --version | grep -q "^ispconfig-rest-cli [0-9]" || fail "--version"
ispconfig-rest-cli dns soa create --help | grep -q "field origin" || fail "command help"
cat > /tmp/server.py <<"PY"
import http.server
class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        ok = self.path == "/api/v1/dns/soa/7" and self.headers["X-API-Key"] == "test"
        self.send_response(200 if ok else 400)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(b"{\"id\": 7}")
server = http.server.HTTPServer(("127.0.0.1", 8099), Handler)
print("ready", flush=True)
server.handle_request()
PY
python3 /tmp/server.py > /tmp/ready 2>/dev/null &
for _ in $(seq 50); do grep -q ready /tmp/ready && break; sleep 0.1; done
ISPC_REST_URL=http://127.0.0.1:8099 ISPC_REST_KEY=test ispconfig-rest-cli dns soa get 7 | grep -q "\"id\": 7" || fail "request"
echo "ALL CHECKS PASSED"
'

for image in ubuntu:22.04 ubuntu:24.04 ubuntu:26.04; do
  echo "== deb on $image"
  docker run --rm "${labels[@]}" -e DEBIAN_FRONTEND=noninteractive -v "${debs[0]}":/pkg/cli.deb:ro "$image" bash -euo pipefail -c "
    apt-get update -qq
    apt-get install -y -qq /pkg/cli.deb >/dev/null
    $check"
done

for file in "${wheels[0]}" "${sdists[0]}"; do
  echo "== pip install ${file##*/}"
  docker run --rm "${labels[@]}" --user "$(id -u):$(id -g)" -e HOME=/tmp -v "$file":"/tmp/${file##*/}":ro python:3.10-slim bash -euo pipefail -c "
    python -m venv /tmp/venv
    /tmp/venv/bin/pip install --quiet /tmp/${file##*/}
    PATH=/tmp/venv/bin:\$PATH
    $check"
done
