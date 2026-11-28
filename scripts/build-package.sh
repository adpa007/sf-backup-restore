#!/usr/bin/env bash
# Builds dist/function-app.zip: the function app source. Azure installs the Python packages (remote build).
set -euo pipefail
cd "$(dirname "$0")/../backend"
rm -f ../dist/function-app.zip
mkdir -p ../dist
zip -qr ../dist/function-app.zip function_app.py host.json requirements.txt sfbackup -x '*__pycache__*' '*.pyc'
echo "Built dist/function-app.zip ($(du -h ../dist/function-app.zip | cut -f1))"
