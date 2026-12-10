#!/usr/bin/env bash
# Draw the example reports the README links to, as a static site.
#   scripts/site.sh <directory>
set -euo pipefail
cd "$(dirname "$0")/.."

out="${1:?usage: scripts/site.sh <directory>}"
mkdir -p "$out"
out="$(cd "$out" && pwd)"
manifest=src/earful/scripted/releases.py
newest="$(python3 "$manifest" --newest livekit-agents)"
oldest="$(python3 "$manifest" --oldest livekit-agents)"
oldest_pc="$(python3 "$manifest" --oldest pipecat-ai)"
release="${newest%% *}"
bin="$PWD/.venvs/lk-$release/bin"
[ -x "$bin/earful" ] || scripts/make_env.sh

work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT

# The search exits 1: it finds the failure the example is about.
status=0
(cd examples/booking && "$bin/earful" search test_booking:booking --keep A2/rule --out "$work" >/dev/null) || status=$?
[ "$status" -eq 1 ] || { echo "the search of examples/booking exited $status, not 1" >&2; exit 1; }
"$bin/earful" report "$work/lk-$release.booking.A2-rule" -o "$out/booking.html" >/dev/null
"$bin/earful" report "tests/bundles/lk-${oldest%% *}.book_then_interrupt.A2-rule" -o "$out/livekit-3702.html" >/dev/null
"$bin/earful" report "tests/bundles/lk-${oldest%% *}.speak_over_new_turn.L2-rule-b" \
  -o "$out/livekit-5509.html" >/dev/null
"$bin/earful" report "tests/bundles/lk-${oldest%% *}.realtime_book_then_interrupt.A2-rule" \
  -o "$out/livekit-6569.html" >/dev/null
"$bin/earful" report "tests/bundles/pc-${oldest_pc%% *}.cough_during_tool_call.L1-milestone-3" \
  -o "$out/pipecat-5823.html" >/dev/null

cat >"$out/index.html" <<'HTML'
<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Earful failure timelines</title>
<style>
  :root {
    color-scheme: light dark;
    --page: #f6f8fa; --text: #1f2328; --surface: #fff;
    --link: #0969da; --rule: #d0d7de; --highlight: #e8f2ff;
  }
  @media (prefers-color-scheme: dark) {
    :root {
      --page: #0d1117; --text: #e6edf3; --surface: #161b22;
      --link: #79b8ff; --rule: #3d444d; --highlight: #132844;
    }
  }
  body { margin: 0; background: var(--page); color: var(--text); font: 1rem/1.5 system-ui, sans-serif; }
  main { max-width: 61rem; margin: clamp(2rem, 7vw, 5rem) auto; padding: 0 1.25rem; }
  h1 { margin: 0 0 .5rem; font-size: clamp(1.75rem, 4vw, 2.5rem); line-height: 1.15; }
  p { max-width: 70ch; }
  a { color: var(--link); text-underline-offset: .18em; }
  :focus-visible { outline: 2px solid var(--link); outline-offset: 3px; }
  .reports { overflow-x: auto; margin: 1.75rem 0; border: 1px solid var(--rule); border-radius: .5rem; }
  table { width: 100%; min-width: 35rem; border-collapse: collapse; background: var(--surface); }
  th, td { padding: .8rem 1rem; text-align: left; vertical-align: top; }
  thead, tbody tr:first-child { background: var(--highlight); }
  tbody tr { border-top: 1px solid var(--rule); }
  tbody th { width: 36%; }
  td:last-child { font-variant-numeric: tabular-nums; }
  code { white-space: nowrap; }
  @media (max-width: 40rem) {
    table { display: block; min-width: 0; }
    thead { position: absolute; width: 1px; height: 1px; overflow: hidden; clip-path: inset(50%); }
    tbody { display: block; }
    tbody tr { display: grid; grid-template-columns: 1fr 1.3fr; }
    tbody th { grid-column: 1 / -1; width: auto; padding-bottom: .2rem; }
    td { padding-top: .25rem; padding-bottom: .35rem; }
    td:last-child { grid-column: 1 / -1; padding-bottom: .8rem; }
  }
</style>
</head>
<body>
<main>
  <h1>Earful failure timelines</h1>
  <p>Each report shows a failed voice-agent run. Select a finding to highlight its evidence on the timeline.</p>
  <div class="reports" role="region" aria-label="Failure reports" tabindex="0">
    <table role="table">
      <thead>
        <tr><th scope="col">Failure timeline</th><th scope="col">Case</th><th scope="col">Broken rule</th><th scope="col">Affected releases tested</th></tr>
      </thead>
      <tbody>
        <tr>
          <th scope="row"><a href="booking.html">A booking commits twice after a timeout</a></th>
          <td><a href="https://github.com/smartfox96/earful#quickstart">Quickstart</a></td>
          <td><code>A2/rule</code></td><td>Application retry logic</td>
        </tr>
        <tr>
          <th scope="row"><a href="livekit-3702.html">A lost tool result leads to a duplicate booking</a></th>
          <td><a href="https://github.com/livekit/agents/issues/3702">LiveKit #3702</a></td>
          <td><code>A2/rule</code><br><code>M2/rule d</code></td><td>1.5.6, 1.5.7, 1.6.5</td>
        </tr>
        <tr>
          <th scope="row"><a href="livekit-5509.html">A reply starts over a new user turn</a></th>
          <td><a href="https://github.com/livekit/agents/issues/5509">LiveKit #5509</a></td>
          <td><code>L2/rule b</code></td><td>1.5.6</td>
        </tr>
        <tr>
          <th scope="row"><a href="livekit-6569.html">An interrupted realtime tool call books twice</a></th>
          <td><a href="https://github.com/livekit/agents/issues/6569">LiveKit #6569</a></td>
          <td><code>A2/rule</code></td><td>1.5.6, 1.5.7, 1.6.5, 1.6.6</td>
        </tr>
        <tr>
          <th scope="row"><a href="pipecat-5823.html">A cough silences the reply to a committed booking</a></th>
          <td><a href="https://github.com/pipecat-ai/pipecat/issues/5823">Pipecat #5823</a></td>
          <td><code>L1/milestone 3</code></td><td>1.16.0, 1.17.0</td>
        </tr>
      </tbody>
    </table>
  </div>
  <p><a href="https://github.com/smartfox96/earful">Earful on GitHub</a></p>
</main>
</body>
</html>
HTML
ls "$out"
