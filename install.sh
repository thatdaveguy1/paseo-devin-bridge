#!/bin/bash
# Optional installer for paseo-devin-bridge.
# Symlinks the supervisor into ~/.local/bin/ and creates the devin-supervisor-stdio symlink.
# You can also do this manually — see README.md for details.
set -eu

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
SRC="$SCRIPT_DIR/src/devin_paseo_supervisor.py"
DEST_DIR="${HOME}/.local/bin"
DEST="$DEST_DIR/devin-paseo-supervisor.py"
STDIO_LINK="$DEST_DIR/devin-supervisor-stdio"

if [ ! -f "$SRC" ]; then
    echo "Error: $SRC not found. Run this script from the repo root." >&2
    exit 1
fi

mkdir -p "$DEST_DIR"

# Install the supervisor
ln -sf "$SRC" "$DEST"
echo "Installed: $DEST -> $SRC"

# Create the stdio symlink (Paseo's config points at this name)
ln -sf "$DEST" "$STDIO_LINK"
echo "Installed: $STDIO_LINK -> $DEST"

echo ""
echo "Done. Add the following to your Paseo config (~/.paseo/config.json) under agents.providers:"
echo ''
echo '  "devin": {'
echo '    "enabled": true,'
echo '    "command": ["'"$STDIO_LINK"'"]'
echo '  }'
