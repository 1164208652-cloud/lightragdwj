#!/usr/bin/env bash
# Assemble the development bundle (source tree + offline deps + prebuilt WebUI).
#
#   multihop_demo/deploy/package_dev_bundle.sh
#   -> multihop_demo/dist/lightrag-dev-bundle/  (+ .zip, ~130 MB)
#
# Why `git archive` rather than copying the tree: it emits exactly the TRACKED
# files, so .venv/ (347 MB), lightrag_webui/node_modules/ (992 MB), .uv-cache/,
# .bun/ and the 1 GB image tar cannot leak in by omission. Everything the bundle
# ALSO needs but does not track -- the built WebUI, the ready-made index, the
# wheelhouse -- is copied in afterwards, explicitly.
#
# Deliberately NOT included:
#   .env          live API keys -- the bundle ships env.template with blanks
#   .git/         9.3 MB of history; the recipient can init their own
#   *.tar         the 1 GB docker image, shipped as its own artifact
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
DIST="$REPO_ROOT/multihop_demo/dist"
OUT="$DIST/lightrag-dev-bundle"
WHEELHOUSE="$DIST/wheelhouse-win-py312"
INDEX_SRC="$REPO_ROOT/rag_storage_multihop"
WEBUI_SRC="$REPO_ROOT/lightrag/api/webui"

EXPECTED_SUFFIX="multihop_demo/dist/lightrag-dev-bundle"
if [[ "$OUT" != *"$EXPECTED_SUFFIX" ]]; then
    echo "refusing to run: unexpected output path $OUT" >&2
    exit 1
fi
if [[ ! -d "$WHEELHOUSE" ]]; then
    echo "refusing to run: build the wheelhouse first (build_wheelhouse.sh)" >&2
    exit 1
fi
if [[ ! -f "$WEBUI_SRC/index.html" ]]; then
    echo "refusing to run: no built WebUI at $WEBUI_SRC (bun run build in lightrag_webui)" >&2
    exit 1
fi

echo "== clean $OUT"
rm -rf "$OUT"
mkdir -p "$OUT"

echo "== tracked source (git archive: untracked build junk cannot leak in)"
git -C "$REPO_ROOT" archive --format=tar HEAD | tar -x -C "$OUT"
echo "   $(find "$OUT" -type f | wc -l | tr -d ' ') files"

echo "== prebuilt WebUI (so the recipient needs no bun for a first run)"
mkdir -p "$OUT/lightrag/api/webui"
cp -R "$WEBUI_SRC/." "$OUT/lightrag/api/webui/"

echo "== ready-made index"
mkdir -p "$OUT/data/rag_storage" "$OUT/data/inputs" "$OUT/data/prompts"
find "$INDEX_SRC" -maxdepth 1 -type f \( -name '*.json' -o -name '*.graphml' \) \
    -exec cp {} "$OUT/data/rag_storage/" \;

echo "== wheelhouse"
cp -R "$WHEELHOUSE" "$OUT/wheelhouse-win-py312"

echo "== deployment templates and docs"
cp "$SCRIPT_DIR/docker-compose.yml" "$OUT/"
cp "$SCRIPT_DIR/env.template" "$OUT/"
cp "$SCRIPT_DIR/start.bat" "$OUT/"
cp "$SCRIPT_DIR/stop.bat" "$OUT/"
cp "$SCRIPT_DIR/README-WINDOWS.md" "$OUT/"
cp "$SCRIPT_DIR/README-OFFLINE.md" "$OUT/"
cp "$SCRIPT_DIR/README-DEV.md" "$OUT/"

echo "== .bat to CRLF"
for bat in "$OUT"/*.bat; do
    sed -i '' -e 's/\r$//' -e 's/$/\r/' "$bat" 2>/dev/null \
        || sed -i -e 's/\r$//' -e 's/$/\r/' "$bat"
done

echo "== secret scan"
# The gate is the ACTUAL secret values from .env, not a generic sk- pattern.
# A generic pattern matches upstream files that legitimately carry key-shaped
# placeholders (env.docker-compose-full, an unofficial example script) plus CSS
# class names inside the minified KaTeX bundle ("sk-image-linear-from-pos"), so
# as a gate it fails on every build and teaches nothing. Precision matters more
# than breadth: what must never ship is OUR key.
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

if [[ -f "$OUT/.env" ]]; then
    echo "FAILED: a .env was copied into the bundle" >&2
    exit 1
fi
echo "   no .env present"

# Informational only: key-shaped strings a reviewer may ask about.
shaped=$(grep -rEl 'sk-[A-Za-z0-9_-]{20,}' "$OUT" 2>/dev/null | grep -v 'env.template$' || true)
if [[ -n "$shaped" ]]; then
    count=$(printf '%s\n' "$shaped" | wc -l | tr -d ' ')
    echo "   NOTE: $count file(s) contain key-SHAPED strings -- upstream placeholders"
    echo "   and a minified KaTeX bundle, not our secrets. Listed for review:"
    printf '%s\n' "$shaped" | sed "s|^$OUT/|     |"
fi

echo "== zip"
ZIP="$DIST/lightrag-dev-bundle.zip"
rm -f "$ZIP"
(cd "$DIST" && zip -qr "$(basename "$ZIP")" "$(basename "$OUT")")
ls -lh "$ZIP" | sed 's/^/   /'
shasum -a 256 "$ZIP" | sed 's/^/   sha256 /'

echo
echo "== top-level contents"
(cd "$OUT" && ls -1 | sed 's/^/   /')
echo
echo "Send: $ZIP"
echo "The recipient still needs: the Windows x64 Python 3.12 installer,"
echo "and (for bun-based frontend work) the bun binary. The docker image is a"
echo "separate artifact: multihop_demo/dist/lightrag-image.tar"
