#!/usr/bin/env bash
#
# Builds the remote client from the committed tree: a .deb and the PyPI wheel and sdist.
#
#   scripts/build-cli.sh <version> [output dir]      (default: dist; Python files go to <output dir>/pypi)
#
# Needs only docker, git and tar on the host. The version must equal the VERSION file.
set -euo pipefail

version="${1:?usage: scripts/build-cli.sh <version> [output dir]}"
out="${2:-dist}"
root="$(git -C "$(dirname "$0")/.." rev-parse --show-toplevel)"
cd "$root"

[ "$version" = "$(tr -d '[:space:]' < VERSION)" ] || { echo "version $version differs from VERSION $(cat VERSION)" >&2; exit 1; }
[[ "$version" =~ ^[0-9]+\.[0-9]+\.[0-9]+(-fork\.[0-9]+)?$ ]] || { echo "version must be X.Y.Z or X.Y.Z-fork.N: $version" >&2; exit 1; }
# PEP 440 has no -fork.N; a post release sorts after X.Y.Z and is installed by default
pyversion="${version/-fork./.post}"

uid="$(id -u):$(id -g)"
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
mkdir -p "$work/src" "$work/dist" "$out/pypi"
git archive HEAD api cli VERSION | tar -x -C "$work/src"
sed -i "s/^version = \"0.0.0\"$/version = \"$pyversion\"/" "$work/src/cli/pyproject.toml"

labels=(--label local.repo=non7top/ispconfig-rest --label "local.purpose=build the ispconfig-rest client" --label local.lifecycle=disposable)

docker run --rm "${labels[@]}" --user "$uid" -e HOME=/tmp -v "$work":/work -w /work/src python:3.12-slim bash -euc '
  pip install --quiet --no-warn-script-location --user pyyaml==6.0.2 build==1.2.2.post1
  python cli/build_spec.py api/openapi.yaml cli/ispconfig_rest_cli/api.json
  python -m build --outdir /work/dist cli'

package="$work/pkg/usr/lib/python3/dist-packages/ispconfig_rest_cli"
mkdir -p "$package" "$work/pkg/DEBIAN" "$work/pkg/usr/bin" "$work/pkg/usr/share/doc/ispconfig-rest-cli"
install -m 0644 "$work"/src/cli/ispconfig_rest_cli/{__init__.py,__main__.py,api.json} "$package/"
printf '#!/bin/sh\nexec /usr/bin/python3 -I -m ispconfig_rest_cli "$@"\n' > "$work/pkg/usr/bin/ispconfig-rest-cli"
chmod 0755 "$work/pkg/usr/bin/ispconfig-rest-cli"
install -m 0644 "$work/src/cli/README.md" "$work/pkg/usr/share/doc/ispconfig-rest-cli/"
size="$(du -sk "$work/pkg" | cut -f1)"
sed -e "s/@VERSION@/$version/" -e "s/@SIZE@/$size/" "$work/src/cli/control.in" > "$work/pkg/DEBIAN/control"
find "$work/pkg" -type d -exec chmod 0755 {} +

docker run --rm "${labels[@]}" --user "$uid" -v "$work":/work debian:stable-slim \
  dpkg-deb --root-owner-group --build /work/pkg "/work/dist/ispconfig-rest-cli_${version}_all.deb"

install -m 0644 "$work"/dist/*.deb "$out/"
install -m 0644 "$work"/dist/*.whl "$work"/dist/*.tar.gz "$out/pypi/"
ls "$out" "$out/pypi"
