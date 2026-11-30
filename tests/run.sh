#!/usr/bin/env bash
set -euo pipefail

test_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
plugin_dir="$(cd -- "$test_dir/.." && pwd)"

export PYTHONDONTWRITEBYTECODE=1
python3 -I -m unittest discover -s "$test_dir" -p 'test_*.py' -v
jq empty "$plugin_dir/manifest.json"
[[ "$(jq -r .version "$plugin_dir/manifest.json")" == "$(<"$plugin_dir/VERSION")" ]] || { echo "VERSION and manifest.json disagree" >&2; exit 1; }

# These need an Omarchy install (its shell modules and CLI); CI runs the rest.
if command -v omarchy >/dev/null && [[ -d /usr/share/omarchy/shell ]]; then
  omarchy plugin validate "$plugin_dir"
  imports="$(mktemp -d)"
  trap 'rm -rf "$imports"' EXIT
  ln -s /usr/share/omarchy/shell "$imports/qs" # the qs.* imports resolve through a folder named qs
  /usr/lib/qt6/bin/qmllint -I "$imports" "$plugin_dir/Panel.qml" "$plugin_dir/Service.qml"
fi
printf 'All checks passed.\n'
