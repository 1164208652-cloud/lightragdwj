#!/usr/bin/env bash
# Build a Windows / CPython 3.12 wheelhouse for offline `pip install`.
#
#   multihop_demo/deploy/build_wheelhouse.sh
#   -> multihop_demo/dist/wheelhouse-win-py312/   (~110 MB, ~156 wheels)
#
# Two traps this script exists to avoid, both hit while building it by hand:
#
# 1. `pip download` evaluates environment markers against the RUNNING
#    interpreter, not against --platform. Run on macOS it drops every package
#    whose marker is `sys_platform == "win32"` -- here colorama,
#    opentelemetry-api and tzdata -- and the offline install then fails on the
#    target machine.
#
# 2. `uv pip compile` RE-RESOLVES and can pick newer versions than uv.lock holds
#    (measured: urllib3 2.8.0 vs the locked 2.7.0, uvicorn 0.54.0 vs 0.46.0).
#    Downloading from it alongside the lock-derived set left both versions in one
#    directory, and `pip install --find-links` picks the HIGHEST -- so the target
#    would silently get versions the project never tested against.
#
# Therefore: uv.lock is the only version authority for the download, the
# Windows-targeted compile is used for NAME COVERAGE only, and the final step
# refuses to produce a directory holding two versions of one package.
#
# Requires: uv on PATH (or UV_BIN), and a python with pip (PYTHON, default python3).
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
DIST="$REPO_ROOT/multihop_demo/dist"
OUT="$DIST/wheelhouse-win-py312"
LOCK_REQS="$DIST/requirements-lock.txt"
WIN_REQS="$DIST/requirements-windows.txt"

PYTHON="${PYTHON:-python3}"
UV_BIN="${UV_BIN:-uv}"
UV_PLATFORM="x86_64-pc-windows-msvc"
PIP_PLATFORM="win_amd64"
PYVER="3.12"
ABI="cp312"

EXPECTED_SUFFIX="multihop_demo/dist/wheelhouse-win-py312"
if [[ "$OUT" != *"$EXPECTED_SUFFIX" ]]; then
    echo "refusing to run: unexpected output path $OUT" >&2
    exit 1
fi

export UV_CACHE_DIR="${UV_CACHE_DIR:-$REPO_ROOT/.uv-cache}"
export UV_PYTHON_INSTALL_DIR="${UV_PYTHON_INSTALL_DIR:-$REPO_ROOT/.uv-python}"

DOWNLOAD_ARGS=(
    --platform "$PIP_PLATFORM" --python-version "$PYVER"
    --implementation cp --abi "$ABI"
    --only-binary=:all: --no-deps
)

echo "== clean $OUT"
rm -rf "$OUT"
mkdir -p "$OUT"

echo "== lock-derived pins (the only version authority)"
"$UV_BIN" export --extra test --no-hashes --no-emit-project -o "$LOCK_REQS"
echo "   $(grep -cE '^[A-Za-z0-9]' "$LOCK_REQS") pinned entries"

echo "== pass 1: download the pins"
"$PYTHON" -m pip download -r "$LOCK_REQS" "${DOWNLOAD_ARGS[@]}" -d "$OUT" >/dev/null
echo "   $(find "$OUT" -name '*.whl' | wc -l | tr -d ' ') wheels"

echo "== name coverage against a Windows-targeted resolve"
"$UV_BIN" pip compile "$REPO_ROOT/pyproject.toml" --extra test \
    --python-platform "$UV_PLATFORM" --python-version "$PYVER" -o "$WIN_REQS" >/dev/null

MISSING="$(
    "$PYTHON" - "$WIN_REQS" "$OUT" <<'PY'
import re, sys, pathlib

win, out = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2])
names = {}
for line in win.read_text().splitlines():
    match = re.match(r"^([A-Za-z0-9_.\-]+)==([^;\s]+)", line.split("#")[0].strip())
    if match:
        names[re.sub(r"[-_.]+", "-", match.group(1)).lower()] = match.group(2)
have = {re.sub(r"[-_.]+", "-", w.name.split("-")[0]).lower() for w in out.glob("*.whl")}
print(" ".join(f"{n}=={v}" for n, v in names.items() if n not in have))
PY
)"

if [[ -n "${MISSING// /}" ]]; then
    echo "   skipped by host-marker evaluation, fetching now:"
    for item in $MISSING; do echo "     $item"; done
    # shellcheck disable=SC2086
    "$PYTHON" -m pip download $MISSING "${DOWNLOAD_ARGS[@]}" -d "$OUT" >/dev/null
else
    echo "   nothing was skipped"
fi

echo "== verifying"
"$PYTHON" - "$WIN_REQS" "$OUT" <<'PY'
import re, sys, pathlib
from collections import defaultdict

win, out = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2])
required = {
    re.sub(r"[-_.]+", "-", m.group(1)).lower()
    for line in win.read_text().splitlines()
    if (m := re.match(r"^([A-Za-z0-9_.\-]+)==", line.split("#")[0].strip()))
}

whls = sorted(out.glob("*.whl"))
by_name = defaultdict(list)
for whl in whls:
    by_name[re.sub(r"[-_.]+", "-", whl.name.split("-")[0]).lower()].append(whl.name)

missing = sorted(required - set(by_name))
stray = [w.name for w in whls if not w.name.endswith(("win_amd64.whl", "none-any.whl"))]
dupes = {n: f for n, f in by_name.items() if len(f) > 1}

print(f"   required for windows : {len(required)}")
print(f"   wheels present       : {len(whls)}")
print(f"   missing              : {len(missing)} {missing}")
print(f"   non-windows wheels   : {len(stray)} {stray[:5]}")
print(f"   duplicate versions   : {len(dupes)}")
for name, files in list(dupes.items())[:6]:
    print(f"     {name}: {files}")

problems = []
if missing:
    problems.append("missing packages")
if stray:
    problems.append("non-windows wheels")
if dupes:
    problems.append("duplicate versions (pip --find-links would pick the highest)")
if problems:
    raise SystemExit("wheelhouse is NOT safe to ship: " + ", ".join(problems))
print("   OK")
PY

du -sh "$OUT" | sed 's/^/   size: /'
echo
echo "Install on the target machine with:"
echo "  pip install --no-index --find-links wheelhouse-win-py312 -e \".[test]\""
echo
echo "NOT included:"
echo "  * Python 3.12 itself -- carry the Windows x64 installer separately"
echo "  * spaCy models zh_core_web_sm / en_core_web_sm -- needed only by"
echo "    DOCX_SMART_HEADING (default false), and not published on PyPI"
echo "  * libcairo -- native library cairosvg imports at runtime; without it SVG"
echo "    images are skipped (non-fatal). Windows needs the GTK3 runtime."
