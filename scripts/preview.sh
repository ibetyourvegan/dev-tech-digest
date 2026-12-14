#!/usr/bin/env bash
# Local preview of the digest page.
# Copies sample data next to the page (site/data/ is git-ignored) and serves site/
# on http://127.0.0.1:8765/ . Stop it with Ctrl+C.
#
# Optional: SAMPLE_DIR=/path/to/json/folder scripts/preview.sh
# serves other data files, e.g. a real data folder produced by `python -m digest.run`.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SAMPLE_DIR="${SAMPLE_DIR:-$ROOT/tests/fixtures/sample-data}"
PORT="${PORT:-8765}"

mkdir -p "$ROOT/site/data"
rm -f "$ROOT/site/data/"*.json
for name in videos.json status.json daily.json; do
  if [ -f "$SAMPLE_DIR/$name" ]; then
    cp "$SAMPLE_DIR/$name" "$ROOT/site/data/$name"
  fi
done

echo "Serving $ROOT/site on http://127.0.0.1:$PORT/ (data from $SAMPLE_DIR)"
exec python3 -m http.server "$PORT" --bind 127.0.0.1 --directory "$ROOT/site"
