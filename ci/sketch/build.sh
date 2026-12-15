#!/bin/sh
# Feasibility test: build Stately Sketch as static files only (no server, no API routes).
set -eu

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

echo "== output files"
find . -path ./node_modules -prune -o \( -name '*.html' -o -name '*.js' -o -name '*.css' \) -newer package.json -type f -print | grep -v node_modules | sort | head -80
echo "== html files"
find . -path ./node_modules -prune -o -name '*.html' -newer package.json -type f -print
for f in $(find . -path ./node_modules -prune -o -name 'index.html' -newer package.json -type f -print); do
  echo "== $f"
  head -c 3000 "$f"
  echo
done
echo "== external hosts referenced by the built files"
find . -path ./node_modules -prune -o \( -name '*.html' -o -name '*.js' \) -newer package.json -type f -print \
  | xargs grep -ohE 'https://[a-zA-Z0-9.-]+' | sort | uniq -c | sort -rn | head -30
