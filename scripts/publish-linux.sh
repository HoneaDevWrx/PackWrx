#!/usr/bin/env bash
set -euo pipefail

VERSION="${1:-1.0.0}"
RUNTIME="${2:-linux-x64}"
VERSION="${VERSION#v}"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
OUT_DIR="$REPO_ROOT/artifacts"
STAGE_DIR="$OUT_DIR/stage-$RUNTIME"
PKG_STAGE="$STAGE_DIR/package"
BIN_STAGE="$STAGE_DIR/bin"

mkdir -p "$OUT_DIR"
rm -rf "$STAGE_DIR"
mkdir -p "$PKG_STAGE" "$BIN_STAGE"

echo "Staging PackWrx Linux distributable ($VERSION, $RUNTIME)..."
cp "$REPO_ROOT/pyproject.toml" "$PKG_STAGE/pyproject.toml"
cp "$REPO_ROOT/LICENSE" "$PKG_STAGE/LICENSE"
cp "$REPO_ROOT/README.md" "$PKG_STAGE/README.md"
cp "$REPO_ROOT/LICENSE" "$STAGE_DIR/LICENSE"
if [[ -f "$REPO_ROOT/THIRD-PARTY-NOTICES.txt" ]]; then
  cp "$REPO_ROOT/THIRD-PARTY-NOTICES.txt" "$PKG_STAGE/THIRD-PARTY-NOTICES.txt"
  cp "$REPO_ROOT/THIRD-PARTY-NOTICES.txt" "$STAGE_DIR/THIRD-PARTY-NOTICES.txt"
fi

for folder in src docs examples assets; do
  if [[ -d "$REPO_ROOT/$folder" ]]; then
    cp -a "$REPO_ROOT/$folder" "$PKG_STAGE/$folder"
  fi
done

find "$PKG_STAGE" -depth \( -name '__pycache__' -o -name '.pytest_cache' -o -name '.venv' -o -name 'build' -o -name 'dist' -o -name 'artifacts' -o -name '*.egg-info' \) -exec rm -rf {} +

printf '%s' "$VERSION" > "$STAGE_DIR/.packwrx-version"

# Stamp release version into staged copy only (leave git working tree clean)
python3 - "$PKG_STAGE" "$VERSION" <<'PY'
import pathlib, re, sys
pkg = pathlib.Path(sys.argv[1])
ver = sys.argv[2]
pep = ver
m = re.match(r'^(\d+\.\d+\.\d+)-(\d+)(?:-(alpha|a|beta|b|rc)\.?(\d+))?$', ver, re.I)
if m:
    pep = f"{m.group(1)}.{m.group(2)}"
    if m.group(3):
        pre = {'alpha': 'a', 'beta': 'b'}.get(m.group(3).lower(), m.group(3).lower())
        pep += f"{pre}{m.group(4)}"
pp = pkg / 'pyproject.toml'
pp.write_text(re.sub(r'(?m)^version\s*=\s*"[^"]+"', f'version = "{pep}"', pp.read_text(encoding='utf-8')), encoding='utf-8')
init_py = pkg / 'src' / 'packwrx' / '__init__.py'
if init_py.is_file():
    init_py.write_text(re.sub(r'(?m)^__version__\s*=\s*"[^"]+"', f'__version__ = "{ver}"', init_py.read_text(encoding='utf-8')), encoding='utf-8')
PY

cat > "$BIN_STAGE/packwrx" << 'EOF'
#!/usr/bin/env bash
set -euo pipefail
SOURCE="${BASH_SOURCE[0]}"
_hops=0
while [[ -L "$SOURCE" ]]; do
  _hops=$((_hops + 1))
  if (( _hops > 40 )); then
    echo "Error: too many symlink levels resolving $SOURCE" >&2
    exit 1
  fi
  DIR="$(cd -P "$(dirname "$SOURCE")" && pwd)"
  SOURCE="$(readlink "$SOURCE")"
  [[ "$SOURCE" != /* ]] && SOURCE="$DIR/$SOURCE"
done
SCRIPT_DIR="$(cd -P "$(dirname "$SOURCE")" && pwd)"
PACKWRX_HOME="$(cd "$SCRIPT_DIR/.." && pwd)"
export PACKWRX_HOME

if [[ -n "${PACKWRX_PYTHON:-}" && -x "${PACKWRX_PYTHON}" ]]; then
  exec "${PACKWRX_PYTHON}" -m packwrx "$@"
fi

if touch "$PACKWRX_HOME/.write-test" 2>/dev/null; then
  rm -f "$PACKWRX_HOME/.write-test"
  VENV_DIR="$PACKWRX_HOME/.venv"
else
  VENV_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/packwrx/venv"
fi
VENV_PY="$VENV_DIR/bin/python"

NEEDS_VENV=0
if [[ ! -x "$VENV_PY" ]]; then
  NEEDS_VENV=1
elif [[ -f "$PACKWRX_HOME/.packwrx-version" ]] && ! cmp -s "$PACKWRX_HOME/.packwrx-version" "$VENV_DIR/.packwrx-version" 2>/dev/null; then
  NEEDS_VENV=1
fi

if [[ "$NEEDS_VENV" == "1" ]]; then
  echo "Initializing PackWrx environment at $VENV_DIR..."
  mkdir -p "$(dirname "$VENV_DIR")"
  python3 -m venv "$VENV_DIR"
  "$VENV_PY" -m pip install --upgrade pip
  "$VENV_PY" -m pip install --upgrade --force-reinstall "$PACKWRX_HOME/package"
  if [[ -f "$PACKWRX_HOME/.packwrx-version" ]]; then
    cp "$PACKWRX_HOME/.packwrx-version" "$VENV_DIR/.packwrx-version"
  fi
fi

exec "$VENV_PY" -m packwrx "$@"
EOF
chmod 0755 "$BIN_STAGE/packwrx"

PACKWRX_CMD=(packwrx)
if [[ -n "${PACKWRX_PYTHON:-}" && -x "${PACKWRX_PYTHON}" ]]; then
  PACKWRX_CMD=("${PACKWRX_PYTHON}" -m packwrx)
elif [[ -x "$REPO_ROOT/.venv/bin/python" ]]; then
  PACKWRX_CMD=("$REPO_ROOT/.venv/bin/python" -m packwrx)
elif ! command -v packwrx >/dev/null 2>&1; then
  PACKWRX_CMD=(python3 -m packwrx)
fi

PAYLOAD_NAME="packwrx-${VERSION}-${RUNTIME}.7z"
PAYLOAD_PATH="$OUT_DIR/$PAYLOAD_NAME"
rm -f "$PAYLOAD_PATH"
echo "Creating internal .7z payload ($PAYLOAD_NAME)..."
"${PACKWRX_CMD[@]}" archive "$STAGE_DIR" "$PAYLOAD_PATH" --format 7z

RUN_NAME="packwrx-installer-${VERSION}-${RUNTIME}.run"
echo "Building PackWrx modern Linux Offline Installer ($RUN_NAME)..."
"${PACKWRX_CMD[@]}" build "$REPO_ROOT/installer/packwrx.packwrx.json" \
  --version "$VERSION" \
  --archive "$PAYLOAD_PATH" \
  --output-dir "$OUT_DIR" \
  --output-name "$RUN_NAME" \
  --platform linux
chmod 0755 "$OUT_DIR/$RUN_NAME"

ONLINE_RUN_NAME="packwrx-online-installer-${VERSION}-${RUNTIME}.run"
echo "Building PackWrx modern Linux Online Installer ($ONLINE_RUN_NAME)..."
"${PACKWRX_CMD[@]}" build "$REPO_ROOT/installer/packwrx.packwrx.json" \
  --version "$VERSION" \
  --online \
  --output-dir "$OUT_DIR" \
  --output-name "$ONLINE_RUN_NAME" \
  --platform linux
chmod 0755 "$OUT_DIR/$ONLINE_RUN_NAME"

(cd "$OUT_DIR" && sha256sum "$RUN_NAME" "$ONLINE_RUN_NAME" "$PAYLOAD_NAME" > SHA256SUMS-linux.txt)
ls -lh "$OUT_DIR/$RUN_NAME" "$OUT_DIR/$ONLINE_RUN_NAME" "$PAYLOAD_PATH"
