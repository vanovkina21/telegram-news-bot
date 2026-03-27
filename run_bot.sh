#!/bin/zsh
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
"$SCRIPT_DIR/.miniforge3/bin/python" "$SCRIPT_DIR/bot.py"
