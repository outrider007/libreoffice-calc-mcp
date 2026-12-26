#!/bin/sh
# Runs the test files side by side; each has its own isolated LibreOffice.
cd "$(dirname "$0")/.." || exit 1
PY="${PY:-$HOME/.local/share/calc-mcp/venv/bin/python}"
out=$(mktemp -d)
# the longest first, so that they do not run alone at the end
[ $# -gt 0 ] || set -- tests/test_attack_[a-d].py tests/test_privacy.py tests/test_history.py tests/test_tools.py $(ls tests/test_*.py | grep -v 'attack\|privacy\|history\|tools')
JOBS=${JOBS:-3}
printf '%s\n' "$@" | xargs -P $JOBS -I{} sh -c 'timeout 170 "$0" -m pytest "$1" --tb=short >"$2/$(basename "$1").log" 2>&1; echo "$? $1" >>"$2/codes"' "$PY" {} "$out"
bad=0      # 5: every test of the file was skipped, as in test_windows.py
for f in "$@"; do
  code=$(grep " $f\$" "$out/codes" | cut -d' ' -f1)
  echo "$f: $(tail -1 "$out/$(basename "$f").log")"
  [ "$code" = 0 ] || [ "$code" = 5 ] || { bad=1; tail -60 "$out/$(basename "$f").log"; }
done
rm -rf "$out"
exit $bad
