#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")"

if ! command -v python3 >/dev/null 2>&1; then
  echo "Python 3.9+ not found. Please install Python 3 first."
  exit 1
fi

exec python3 app.py "$@"
