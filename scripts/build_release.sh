#!/usr/bin/env bash
# Builds the release zip for Decky Settings Changer.
#
# IMPORTANT: Decky Loader 4.x decides how to load the frontend bundle based
# on package.json inside the installed plugin folder:
#   - package.json with "type": "module" -> ESM import() (our dist/index.js is ESM)
#   - no package.json                    -> legacy eval() -> "Unexpected token 'export'"
# Therefore package.json MUST always be part of the release zip.
set -euo pipefail
cd "$(dirname "$0")/.."

npm ci
npm run build

VERSION="$(node -p "require('./package.json').version")"
ZIP="decky-settings-changer-${VERSION}.zip"

rm -f "$ZIP"
zip -r "$ZIP" \
  plugin.json \
  package.json \
  main.py \
  py_modules \
  dist \
  -x "*__pycache__*" -x "*.pyc" -x "*.DS_Store"

echo "Built $ZIP"
unzip -l "$ZIP"
