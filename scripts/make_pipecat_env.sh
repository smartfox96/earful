#!/usr/bin/env bash
# Build the pinned environment for one pipecat-ai release, without LiveKit.
#   scripts/make_pipecat_env.sh [<version> [<resolve-as-of date, YYYY-MM-DD>]]
# With no arguments, build the newest tested release.
# The date runs to the end of that day in UTC. An environment that exists is kept and
# brought up to date.
# EARFUL_PYTHON picks the interpreter of a new environment (default 3.13).
# EARFUL_DIST installs the wheel in that directory in place of the checkout.
# EARFUL_LOCK=check compares the result with compat/pc-<version>.lock.txt, and
# EARFUL_LOCK=write records it there (scripts/env_lock.sh).
set -euo pipefail
export TZ=UTC # uv reads a date in the machine's time zone
cd "$(dirname "$0")/.."

root="$(cd "$(dirname "$0")/.." && pwd)"
manifest="$root/src/earful/scripted/releases.py"
if [ $# -eq 0 ]; then
  newest="$(python3 "$manifest" --newest pipecat-ai)"
  read -r version as_of <<<"$newest"
else
  version="$1"
  as_of="${2:-$(python3 "$manifest" --date pipecat-ai "$version")}"
fi
env_dir=".venvs/pc-$version"

earful=(-e '.[pipecat]')
if [ -n "${EARFUL_DIST:-}" ]; then
  wheel="$(cd "$EARFUL_DIST" && pwd)/$(cd "$EARFUL_DIST" && ls earful-*.whl)"
  earful=("${wheel}[pipecat]")
fi

rm -rf "$env_dir" # anew: a package left from an earlier build would stay at its old version
uv venv -q --python "${EARFUL_PYTHON:-3.13}" "$env_dir"
VIRTUAL_ENV="$env_dir" uv pip install -q --exclude-newer "$as_of" \
  "${earful[@]}" "pipecat-ai==$version" --group test
scripts/env_lock.sh "$env_dir" "compat/pc-$version.lock.txt"

"$env_dir/bin/python" -c 'from importlib.metadata import version; print("pipecat-ai", version("pipecat-ai"))'
