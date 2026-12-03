#!/usr/bin/env bash
# Every check, on every supported release, side by side.
#   scripts/check_all.sh            check against tests/golden/ and tests/bundles/
#   scripts/check_all.sh --update   rewrite them from this machine's runs first
set -euo pipefail
export TZ=UTC # resolution dates use UTC
cd "$(dirname "$0")/.."

# The runs side by side share the processors.
cores="$(getconf _NPROCESSORS_ONLN 2>/dev/null || echo 4)"
manifest=src/earful/scripted/releases.py
lk_list="$(python3 "$manifest" --list livekit-agents)"
pc_list="$(python3 "$manifest" --list pipecat-ai)"
RELEASES=()
PC_RELEASES=()
while IFS= read -r entry; do RELEASES+=("$entry"); done <<<"$lk_list"
while IFS= read -r entry; do PC_RELEASES+=("$entry"); done <<<"$pc_list"
read -r oldest_lk _ <<<"${RELEASES[0]}"
read -r oldest_pc _ <<<"${PC_RELEASES[0]}"
read -r newest_lk _ <<<"${RELEASES[${#RELEASES[@]}-1]}"
shared=$(( cores / ${#RELEASES[@]} ))
export EARFUL_WORKERS="${EARFUL_WORKERS:-$(( shared > 1 ? shared : 1 ))}"
GOLDEN=tests/golden
BUNDLES=tests/bundles
OUT="$(mktemp -d)"
trap 'rm -rf "$OUT"' EXIT

project_version="$(sed -n 's/^version = "\([^"]*\)"$/\1/p' pyproject.toml)"
for entry in "${RELEASES[@]}"; do
  read -r version as_of <<<"$entry"
  py=".venvs/lk-$version/bin/python"
  if [ ! -x "$py" ]; then
    scripts/make_env.sh "$version" "$as_of"
  elif [ "$("$py" -c 'from importlib.metadata import version; print(version("earful"))')" != "$project_version" ]; then
    uv pip install --python "$py" --exclude-newer "$as_of" --no-deps --reinstall-package earful -e .
  fi
done

scripts/lint.sh
for entry in "${PC_RELEASES[@]}"; do
  read -r version as_of <<<"$entry"
  scripts/make_pipecat_env.sh "$version" "$as_of"
done
scripts/wheel_smoke.sh
scripts/quickstart_check.sh
SITE="$(mktemp -d)"
scripts/site.sh "$SITE" >/dev/null
rm -rf "$SITE"

# Run one command per release at once; fail if any of them fails.
side_by_side() {
  local step="$1" pids=() failed=0
  for entry in "${RELEASES[@]}"; do
    read -r version _ <<<"$entry"
    "$step" "$version" >"$OUT/$step.$version" 2>&1 &
    pids+=("$!")
  done
  for pid in "${pids[@]}"; do wait "$pid" || failed=1; done
  for entry in "${RELEASES[@]}"; do
    read -r version _ <<<"$entry"
    cat "$OUT/$step.$version"
  done
  return "$failed"
}

update() {
  echo "=== updating reference ledgers: livekit-agents $1"
  ".venvs/lk-$1/bin/python" scripts/repeat.py --update "$GOLDEN" | grep -E '"(case|identical)"'
}

check() {
  local py=".venvs/lk-$1/bin/python"
  echo "=== livekit-agents $1"
  "$py" -m pytest -q -p no:cacheprovider | tail -1
  "$py" scripts/repeat.py --check "$GOLDEN" | grep -E '"(case|distinct_hashes|identical|matches_committed)"'
  "$py" scripts/spike_3702.py | grep -E '"(durable_reservations_for_one_intent|verdict_[a-z_]+)"'
  "$py" scripts/spike_6569.py | grep -E '"(durable_reservations_for_one_intent|distinct_hashes)"'
  "$py" scripts/spike_5509.py | grep -E '"verdict_[a-z_]+"'
  for kept in "$BUNDLES"/lk-*/; do
    "$py" -m earful replay "$kept" --json | grep -E '"(predicate|reproduced|repeatable|identical_to_recorded|scenario_code_changed)"'
  done
}

if [ "${1:-}" = "--update" ]; then
  # Every release first: the checks below compare each release with all committed ledgers.
  side_by_side update
  for entry in "${PC_RELEASES[@]}"; do
    read -r version _ <<<"$entry"
    echo "=== updating reference ledgers: pipecat-ai $version"
    ".venvs/pc-$version/bin/python" scripts/repeat.py --update "$GOLDEN" | grep -E '"(case|identical)"'
  done
  # The reference bundles are made on the oldest release, which has all three known LiveKit defects.
  echo "=== updating reference bundles: livekit-agents $oldest_lk"
  rm -rf "$BUNDLES"
  # The search exits 1 when a rule breaks, which is what these cases are kept for.
  keep() {
    "$1" -m earful search "$2" --faults none --keep "$3" --out "$BUNDLES" --json || [ $? -eq 1 ]
  }
  keep ".venvs/lk-$oldest_lk/bin/python" earful.livekit.cases:book_then_interrupt "A2/rule" | grep -E '"(directory|distinct_hashes)"'
  keep ".venvs/lk-$oldest_lk/bin/python" earful.livekit.cases:speak_over_new_turn "L2/rule b" | grep -E '"(directory|distinct_hashes)"'
  keep ".venvs/lk-$oldest_lk/bin/python" earful.livekit.cases:realtime_book_then_interrupt "A2/rule" | grep -E '"(directory|distinct_hashes)"'
  echo "=== updating reference bundles: pipecat-ai $oldest_pc"
  keep ".venvs/pc-$oldest_pc/bin/python" earful.pipecat.cases:cough_during_tool_call \
    "L1/milestone 3" | grep -E '"(directory|distinct_hashes)"'
fi

scripts/make_bare_env.sh
.venvs/bare/bin/python scripts/mutate.py --auto-checker

for entry in "${PC_RELEASES[@]}"; do
  read -r version _ <<<"$entry"
  py=".venvs/pc-$version/bin/python"
  echo "=== pipecat-ai $version"
  scripts/ran_every_test.sh --without livekit "$py"
  "$py" scripts/repeat.py --check "$GOLDEN" | grep -E '"(case|distinct_hashes|identical|matches_committed)"'
  "$py" scripts/spike_5823.py
  for kept in "$BUNDLES"/pc-*/; do
    "$py" -m earful replay "$kept" --expect reproduced
  done
done
side_by_side check

echo "=== negative control: real clock, nothing patched (must give different hashes)"
".venvs/lk-$newest_lk/bin/python" scripts/realtime_control.py 2 | grep -E '"(distinct_hashes|kinds_identical|all_marked_invalid)"'
