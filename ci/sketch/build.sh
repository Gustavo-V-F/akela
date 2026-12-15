#!/bin/sh
# Builds Stately Sketch as static files only (no server, no API routes) into $1.
# SKETCH_BASE is the URL path where those files are served, ending in "/".
set -eu

OUT=$(mkdir -p "$1" && cd "$1" && pwd)
: "${SKETCH_BASE:?SKETCH_BASE must be set}"
SKETCH_COMMIT=a29bbd11662e1a64efca9e14e604adf25e9705a4
HERE=$(cd "$(dirname "$0")" && pwd)
WORK=$(mktemp -d)

git clone --quiet https://github.com/statelyai/sketch.git "$WORK/sketch"
cd "$WORK/sketch"
git checkout --quiet "$SKETCH_COMMIT"

# Static build: no Nitro server, no Cloudflare worker, no API routes.
rm -rf server
cp "$HERE/vite.config.ts" vite.config.ts
node "$HERE/patch.mjs"

corepack enable
corepack prepare pnpm@10.32.1 --activate
pnpm install --frozen-lockfile
pnpm exec vite build

test -f dist/client/index.html
cp -R dist/client/. "$OUT"
echo "== asset paths in index.html"
grep -oE '(href|src)="[^"]*"' "$OUT/index.html" | sort -u
find "$OUT" -type d -exec chmod 755 {} +
find "$OUT" -type f -exec chmod 644 {} +
