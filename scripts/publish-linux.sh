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

for folder in src docs examples assets; do
  if [[ -d "$REPO_ROOT/$folder" ]]; then
    cp -a "$REPO_ROOT/$folder" "$PKG_STAGE/$folder"
  fi
done

find "$PKG_STAGE" -depth \( -name '__pycache__' -o -name '.pytest_cache' -o -name '.venv' -o -name 'build' -o -name 'dist' -o -name 'artifacts' -o -name '*.egg-info' \) -exec rm -rf {} +

cat > "$BIN_STAGE/packwrx" << 'EOF'
#!/usr/bin/env bash
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PACKWRX_HOME="$(cd "$SCRIPT_DIR/.." && pwd)"
export PACKWRX_HOME
VENV_PY="$PACKWRX_HOME/.venv/bin/python"

if [[ -n "${PACKWRX_PYTHON:-}" && -x "${PACKWRX_PYTHON}" ]]; then
  exec "${PACKWRX_PYTHON}" -m packwrx "$@"
fi

if [[ ! -x "$VENV_PY" ]]; then
  echo "Initializing PackWrx environment at $PACKWRX_HOME/.venv..."
  python3 -m venv "$PACKWRX_HOME/.venv"
  "$VENV_PY" -m pip install --upgrade pip
  "$VENV_PY" -m pip install "$PACKWRX_HOME/package"
fi

exec "$VENV_PY" -m packwrx "$@"
EOF
chmod 0755 "$BIN_STAGE/packwrx"

TARBALL="$OUT_DIR/PackWrx-${VERSION}-${RUNTIME}.tar.gz"
rm -f "$TARBALL"
tar -C "$STAGE_DIR" -czf "$TARBALL" .
echo "Created Linux tarball: $TARBALL"

PACKWRX_CMD="packwrx"
if [[ -n "${PACKWRX_PYTHON:-}" && -x "${PACKWRX_PYTHON}" ]]; then
  PACKWRX_CMD="${PACKWRX_PYTHON} -m packwrx"
elif [[ -x "$REPO_ROOT/.venv/bin/python" ]]; then
  PACKWRX_CMD="$REPO_ROOT/.venv/bin/python -m packwrx"
elif ! command -v packwrx >/dev/null 2>&1; then
  PACKWRX_CMD="python3 -m packwrx"
fi

RUN_NAME="packwrx-installer-${VERSION}-${RUNTIME}.run"
echo "Building PackWrx modern Linux self-installer ($RUN_NAME)..."
$PACKWRX_CMD build "$REPO_ROOT/installer/packwrx.packwrx.json" \
  --version "$VERSION" \
  --source-dir "$STAGE_DIR" \
  --output-dir "$OUT_DIR" \
  --output-name "$RUN_NAME" \
  --platform linux

chmod 0755 "$OUT_DIR/$RUN_NAME"
(cd "$OUT_DIR" && sha256sum "$RUN_NAME" "$(basename "$TARBALL")" > SHA256SUMS-linux.txt)
ls -lh "$OUT_DIR/$RUN_NAME" "$TARBALL"
