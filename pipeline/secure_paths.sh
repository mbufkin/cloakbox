#!/usr/bin/env bash
# Tighten OS-level permissions on the sensitive Cloakbox paths.
#
# Read-only DuckDB stops writes but does NOT sandbox the filesystem, so the real
# isolation is OS file permissions: the decode side must be unreadable by the
# gateway's user. Run this after `build`.
#
# macOS / Linux. (Windows: use `icacls` to grant only your user Full control and
# remove inherited access on %USERPROFILE%\.cloakbox_vault.)
set -euo pipefail

DECODE_DIR="${CLOAKBOX_DECODE_DIR:-$HOME/.cloakbox_vault}"

if [ -d "$DECODE_DIR" ]; then
  chmod 700 "$DECODE_DIR"
  [ -f "$DECODE_DIR/salt.txt" ]      && chmod 600 "$DECODE_DIR/salt.txt"
  [ -f "$DECODE_DIR/mapping.duckdb" ] && chmod 600 "$DECODE_DIR/mapping.duckdb"
  [ -f "$DECODE_DIR/decode_audit.log" ] && chmod 600 "$DECODE_DIR/decode_audit.log"
  echo "Locked down $DECODE_DIR (700) and its contents (600)."
else
  echo "No decode dir at $DECODE_DIR yet — run 'build_cloakbox.py init' first."
fi
