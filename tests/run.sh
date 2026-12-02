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
  # A type or an import that does not resolve stops the shell from loading the widget, so it fails here; the other
  # warnings, mostly members of Omarchy's own types that qmllint can't see, are only shown.
  /usr/lib/qt6/bin/qmllint -I "$imports" --import error --unresolved-type error --missing-type error --unresolved-alias error \
    --id-shadows-member error --read-only-property error \
    "$plugin_dir/Panel.qml" "$plugin_dir/Service.qml"
  # The panel's changes, against a stand-in engine, in a copy of Service.qml with its own config and state folders.
  panel="$imports/panel"
  mkdir -p "$panel/config" "$panel/state"
  cp "$plugin_dir/Service.qml" "$plugin_dir/Model.js" "$test_dir/panel/shell.qml" "$panel/"
  cp "$test_dir/panel/helper" "$panel/omaintain"
  : >"$panel/calls"
  said="$(XDG_CONFIG_HOME="$panel/config" XDG_STATE_HOME="$panel/state" PANEL_TEST_CALLS="$panel/calls" \
    QML_XHR_ALLOW_FILE_READ=1 QML_XHR_ALLOW_FILE_WRITE=1 timeout 90 quickshell -p "$panel" 2>&1 | grep -o 'panel: .*' || true)"
  [[ "$said" == "panel: ok" ]] || { echo "${said:-panel: quickshell gave no answer}" >&2; exit 1; }
fi
printf 'All checks passed.\n'
