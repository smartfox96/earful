#!/usr/bin/env bash
# Build .venvs/lint: both adapters' frameworks at their newest supported release, pytest,
# ruff and mypy. scripts/lint.sh and scripts/mutate.py run in it.
#   scripts/make_lint_env.sh
# An environment that exists is kept and brought up to date.
set -euo pipefail
export TZ=UTC # uv reads a date in the machine's time zone
cd "$(dirname "$0")/.."

env_dir=.venvs/lint
[ -x "$env_dir/bin/python" ] || uv venv -q --python 3.13 "$env_dir"
manifest=src/earful/scripted/releases.py
livekit="$(python3 "$manifest" --newest livekit-agents)"
pipecat="$(python3 "$manifest" --newest pipecat-ai)"
as_of="$(python3 "$manifest" --lint-date)"
VIRTUAL_ENV="$env_dir" uv pip install -q --exclude-newer "$as_of" \
  -e '.[pipecat]' "pipecat-ai==${pipecat%% *}" "livekit-agents==${livekit%% *}" --group test
VIRTUAL_ENV="$env_dir" uv pip install -q --exclude-newer 2026-11-18 --group lint
