#!/usr/bin/env bash
# Installs the External Downloader native messaging host for Firefox (current user).
set -euo pipefail

HOST_NAME="external_downloader"
EXT_ID="external-downloader@local"
SRC_DIR="$(cd "$(dirname "$0")" && pwd)"
INSTALL_DIR="$HOME/.local/share/external-downloader"

case "$(uname -s)" in
  Darwin) MANIFEST_DIR="$HOME/Library/Application Support/Mozilla/NativeMessagingHosts" ;;
  Linux)  MANIFEST_DIR="$HOME/.mozilla/native-messaging-hosts" ;;
  *) echo "Unsupported OS: $(uname -s)"; exit 1 ;;
esac

PYTHON="$(command -v python3 || true)"
[ -n "$PYTHON" ] || { echo "python3 not found. Install it first."; exit 1; }
for tool in curl wget aria2c; do
  command -v "$tool" >/dev/null || echo "Note: $tool not found. Install it if you want to use it as the download engine."
done

mkdir -p "$INSTALL_DIR" "$MANIFEST_DIR"

# Pin the absolute python3 path: Firefox launched from the Dock has a minimal PATH.
{ echo "#!$PYTHON"; tail -n +2 "$SRC_DIR/external_download_host.py"; } > "$INSTALL_DIR/external_download_host.py"
chmod 755 "$INSTALL_DIR/external_download_host.py"

cat > "$MANIFEST_DIR/$HOST_NAME.json" <<EOF
{
  "name": "$HOST_NAME",
  "description": "Runs curl, wget, aria2c or JDownloader for the External Downloader Firefox extension",
  "path": "$INSTALL_DIR/external_download_host.py",
  "type": "stdio",
  "allowed_extensions": ["$EXT_ID"]
}
EOF

echo "Installed host:     $INSTALL_DIR/external_download_host.py"
echo "Installed manifest: $MANIFEST_DIR/$HOST_NAME.json"
echo "Restart Firefox, then use 'Test native host' in the extension's settings."
