#!/usr/bin/env bash
# Publishes site/ (the web tool) to the gh-pages branch, which GitHub Pages serves.
# Fallback for when GitHub Actions is unavailable (the workflow in .github/workflows/pages.yml does the same job, with checks).
# Only the page files are published (main page + the experimental DN-X1600 and DN-X600 pages in x1600/ and x600/). gh-pages is force-pushed: it is a build output, never edit it by hand.
#
#   tools/publish_site.sh              run from anywhere inside the repository, after committing your changes to site/
#   tools/publish_site.sh --copy DIR   only copy the page files to DIR (used by the workflow, so both publish the same files)
set -euo pipefail

ROOT=$(cd "$(dirname "$0")/.." && pwd)
FILES="index.html patcher.js zdeflate.js dspfilter.js dspsendlvl.js patches-extras.js dnflash.js patches.js patches-filter.js filter-settings-menu.jpg x1600/index.html x1600/patches.js x600/index.html x600/patches.js"
copy_files() { mkdir -p "$1/x1600" "$1/x600"; for f in $FILES; do cp "$ROOT/site/$f" "$1/$f"; done; }
if [ "${1:-}" = "--copy" ]; then copy_files "$2"; exit 0; fi

if ! git -C "$ROOT" diff --quiet HEAD -- site; then
  echo "site/ has uncommitted changes. Commit them first so what is published matches the repository." >&2
  exit 1
fi

REMOTE=$(git -C "$ROOT" remote get-url origin)
NAME=$(git -C "$ROOT" config user.name)
EMAIL=$(git -C "$ROOT" config user.email)
SRC=$(git -C "$ROOT" rev-parse --short HEAD)

TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT
copy_files "$TMP"
touch "$TMP/.nojekyll"                                   # serve the files as they are, no Jekyll processing

git -C "$TMP" init -q -b gh-pages
git -C "$TMP" config user.name "$NAME"
git -C "$TMP" config user.email "$EMAIL"
git -C "$TMP" add -A
git -C "$TMP" commit -q -m "Publish site from master $SRC"
git -C "$TMP" push -q --force "$REMOTE" gh-pages
echo "Published site/ from master $SRC to the gh-pages branch."
