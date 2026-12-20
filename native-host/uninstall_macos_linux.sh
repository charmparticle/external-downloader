#!/usr/bin/env bash
set -euo pipefail
case "$(uname -s)" in
  Darwin) MANIFEST_DIR="$HOME/Library/Application Support/Mozilla/NativeMessagingHosts" ;;
  *)      MANIFEST_DIR="$HOME/.mozilla/native-messaging-hosts" ;;
esac
rm -f "$MANIFEST_DIR/external_downloader.json"
rm -rf "$HOME/.local/share/external-downloader"
echo "Removed External Downloader native host."
