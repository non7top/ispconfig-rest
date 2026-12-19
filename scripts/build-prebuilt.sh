#!/usr/bin/env bash
# Build the prebuilt release tarball for one PHP minor: the tracked tree at HEAD plus a vendor/
# installed on that PHP, so the target host needs no Composer.
#
# Usage: scripts/build-prebuilt.sh TAG PHP_MINOR OUT_DIR   (e.g. v1.5.0 8.3 dist)
# Writes OUT_DIR/ispconfig-rest-TAG-phpMINOR.tar.gz and a matching .sha256 file.
set -euo pipefail

[ $# -eq 3 ] || { echo "Usage: $0 TAG PHP_MINOR OUT_DIR" >&2; exit 2; }
tag="$1" minor="$2" out="$3"

[[ "$tag" =~ ^v[0-9]+\.[0-9]+\.[0-9]+(-[0-9A-Za-z.-]+)?$ ]] || { echo "Invalid tag: $tag" >&2; exit 2; }
[[ "$minor" =~ ^[0-9]+\.[0-9]+$ ]] || { echo "Invalid PHP minor: $minor" >&2; exit 2; }
running="$(php -r 'echo PHP_MAJOR_VERSION . "." . PHP_MINOR_VERSION;')"
[ "$running" = "$minor" ] || { echo "Building for PHP $minor needs that PHP; running $running." >&2; exit 1; }

commit="$(git rev-parse HEAD)"
name="ispconfig-rest-${tag}-php${minor}"
mkdir -p "$out"
out="$(cd "$out" && pwd)"
stage="$(mktemp -d "${TMPDIR:-/tmp}/ispconfig-prebuilt.XXXXXXXX")"
trap 'rm -rf -- "$stage"' EXIT

mkdir "$stage/app"
git archive --format=tar HEAD | tar -x -C "$stage/app"

(
  cd "$stage/app"
  COMPOSER_HOME="$stage/composer" composer install --no-dev --optimize-autoloader --no-interaction --no-progress
  printf 'tag=%s\ncommit=%s\nphp_minor=%s\n' "$tag" "$commit" "$minor" > PREBUILT
  # Caches that describe one host's configuration must never ship.
  rm -f bootstrap/cache/config.php bootstrap/cache/events.php bootstrap/cache/routes*.php
  # Development tooling and tests are not part of the runtime.
  rm -rf .claude .specify .windsurf .github specs tests
)

# A reproducible archive: sorted names, commit time, no host owners.
mtime="$(git log -1 --format=%ct HEAD)"
tar --sort=name --mtime="@${mtime}" --owner=0 --group=0 --numeric-owner -C "$stage/app" -cf - . \
  | gzip -n > "$out/$name.tar.gz"
(cd "$out" && sha256sum "$name.tar.gz" > "$name.tar.gz.sha256")
echo "Built $out/$name.tar.gz"
