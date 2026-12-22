#!/usr/bin/env bash
# Assemble the portable Windows bundle.
#
# Run from anywhere:  multihop_demo/deploy/package_portable.sh
# Output:             multihop_demo/dist/lightrag-portable-windows/  (+ .zip)
#
# What it deliberately leaves out, and why each one matters:
#   .env            contains live API keys -- shipping it ships the keys
#   .venv/          macOS arm64 binaries; broken on Windows
#   .uv-python/     macOS arm64 CPython; broken on Windows
#   .bun/           macOS arm64 bun binary; the image already has a built WebUI
#   lightrag.log    may contain document text
#   scan_spool/     server bookkeeping, not part of the index
#
# The script fails the build if an API-key pattern survives into the bundle, so
# a mistake here is caught before the zip exists rather than after it is sent.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
DIST_DIR="$REPO_ROOT/multihop_demo/dist"
OUT="$DIST_DIR/lightrag-portable-windows"
STORAGE_SRC="$REPO_ROOT/rag_storage_multihop"

# Refuse to delete anything that is not exactly the directory this script builds.
EXPECTED_SUFFIX="multihop_demo/dist/lightrag-portable-windows"
if [[ "$OUT" != *"$EXPECTED_SUFFIX" ]]; then
    echo "refusing to run: unexpected output path $OUT" >&2
    exit 1
fi
if [[ ! -d "$STORAGE_SRC" ]]; then
    echo "refusing to run: index not found at $STORAGE_SRC" >&2
    exit 1
fi

echo "== cleaning $OUT"
rm -rf "$OUT"
mkdir -p "$OUT/data/rag_storage" "$OUT/data/inputs" "$OUT/data/prompts" "$OUT/multihop_demo"

echo "== deployment files"
cp "$SCRIPT_DIR/docker-compose.yml" "$OUT/"
cp "$SCRIPT_DIR/env.template" "$OUT/"
cp "$SCRIPT_DIR/start.bat" "$OUT/"
cp "$SCRIPT_DIR/stop.bat" "$OUT/"
cp "$SCRIPT_DIR/README-WINDOWS.md" "$OUT/"
cp "$SCRIPT_DIR/README-OFFLINE.md" "$OUT/"
cp "$SCRIPT_DIR/README-DEV.md" "$OUT/"

echo "== converting .bat files to CRLF (cmd.exe is unreliable with LF-only batch)"
for bat in "$OUT"/*.bat; do
    # Strip any pre-existing CR first so the conversion is idempotent.
    sed -i '' -e 's/\r$//' -e 's/$/\r/' "$bat" 2>/dev/null \
        || sed -i -e 's/\r$//' -e 's/$/\r/' "$bat"
done

echo "== index (23 MB, plain JSON + GraphML -- portable as-is)"
find "$STORAGE_SRC" -maxdepth 1 -type f \
    \( -name '*.json' -o -name '*.graphml' \) \
    -exec cp {} "$OUT/data/rag_storage/" \;
# scan_spool/ is server bookkeeping and is intentionally not copied.

echo "== multihop_demo (optional experiment harness; the server does not need it)"
find "$REPO_ROOT/multihop_demo" -maxdepth 1 -type f -name '*.py' \
    -exec cp {} "$OUT/multihop_demo/" \;
cp "$REPO_ROOT/multihop_demo/README.md" "$OUT/multihop_demo/" 2>/dev/null || true

echo "== secret scan"
# Gate on the ACTUAL secret values in .env rather than a generic sk- pattern.
# A generic pattern is both noisy (it matches upstream placeholder files and CSS
# class names in the KaTeX bundle) and incomplete as a policy; what must never
# ship is our key. Same approach as package_dev_bundle.sh.
secrets=()
if [[ -f "$REPO_ROOT/.env" ]]; then
    while IFS= read -r value; do
        [[ -n "$value" ]] && secrets+=("$value")
    done < <(
        grep -E '^[A-Z_]*(_API_KEY|_BINDING_API_KEY)=' "$REPO_ROOT/.env" \
            | cut -d= -f2- | tr -d '"' | tr -d "'" | grep -v '^[[:space:]]*$' || true
    )
fi
for secret in "${secrets[@]:-}"; do
    [[ -n "${secret:-}" ]] || continue
    if grep -rqF -- "$secret" "$OUT" 2>/dev/null; then
        echo "FAILED: a live key from .env is present in the bundle:" >&2
        grep -rlF -- "$secret" "$OUT" 2>/dev/null | head -3 >&2
        exit 1
    fi
done
echo "   none of the ${#secrets[@]} key(s) in .env appear in the bundle"

echo "== sizes"
du -sh "$OUT/data/rag_storage" "$OUT/multihop_demo" "$OUT" | sed 's/^/   /'

echo "== zip"
ZIP="$DIST_DIR/lightrag-portable-windows.zip"
rm -f "$ZIP"
(cd "$DIST_DIR" && zip -qr "$(basename "$ZIP")" "$(basename "$OUT")")
ls -lh "$ZIP" | sed 's/^/   /'
shasum -a 256 "$ZIP" | sed 's/^/   sha256 /'

echo
echo "== bundle contents"
(cd "$OUT" && find . -type f | sort | sed 's/^/   /')
echo
echo "Send: $ZIP"
