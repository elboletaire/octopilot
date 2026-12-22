#!/usr/bin/env bash
# render-check.sh [view.json]: draw the dashboard mod with a real view. `herdr-app check`
# alone draws it empty, so a crash on a card or in the header passes.
set -euo pipefail
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VIEW="${1:-$DIR/fixtures/view.board.json}"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
cp -R "$DIR/mods/octopilot-dashboard" "$TMP/mod"
python3 - "$TMP/mod/main.js" "$VIEW" <<'PY'
import json, sys, time
main, path = sys.argv[1:]
with open(path) as fh:
    view = json.load(fh)
view["generated_at"] = time.time()
with open(main) as fh:
    code = fh.read()
hook = "    if (checking()) return;\n"
assert code.count(hook) == 1, "main.js: the checking() line of init() moved"
code = code.replace(hook, f"    this.view = {json.dumps(view)};\n    this.showDone = true;\n{hook}")
with open(main, "w") as fh:
    fh.write(code)
PY
herdr-app check "$TMP/mod"
