#!/bin/sh
# Agent Graph hook for Claude Code: PreToolUse (matchers Bash and SendMessage), SubagentStart, SubagentStop.
# Inside a Herdr pane it sets pane metadata tokens for the Herdr Agents sidebar:
#   $subagents  "◐ Explore ×2, Plan"  subagents running now
#   $calls_out  "→ helper, research"  agents/panes this agent reached with the herdr CLI or SendMessage in the last hour
#   $calls_in   "← lead"              agents that reached this one
# It also logs messages between agents of herdr-teams for the team graph, agent-graph.py next to this file.
# Rows that show them, in ~/.config/herdr/config.toml:
#   [ui.sidebar.agents]
#   rows = [["state_icon", "machine", "workspace", "tab"], ["agent"], ["$subagents"], ["$calls_out", "$calls_in"]]
# Outside Herdr it does nothing.
# ponytail: two hooks updating one pane at the same moment can drop one entry (last write wins).
[ "$HERDR_ENV" = 1 ] && [ -n "$HERDR_PANE_ID" ] || exit 0
herdr=${HERDR_BIN_PATH:-herdr}
dir="${XDG_STATE_HOME:-$HOME/.local/state}/herdr-agent-graph"
mkdir -p "$dir" || exit 0
input=$(cat)
event=$(printf '%s' "$input" | jq -r '.hook_event_name // empty')
me=$HERDR_PANE_ID
now=$(date +%s)
cut=$((now - 3600))

# report PANE NAME=VALUE...: an empty value clears the token; tokens expire an hour after their last update
report() {
  rp=$1; shift
  for kv; do set -- "$@" --token "$kv"; shift; done
  "$herdr" pane report-metadata "$rp" --source agent-graph --ttl-ms 3600000 "$@" >/dev/null 2>&1
}

# link PANE out|in LABEL: remember a call for PANE (one entry per label, last hour only), show both directions
link() {
  f="$dir/calls-$1"
  { [ -f "$f" ] && awk -v cut="$cut" -v k="$2 $3" '$1 >= cut && substr($0, index($0, " ") + 1) != k' "$f"; echo "$now $2 $3"; } > "$f.$$"
  mv "$f.$$" "$f"
  report "$1" "calls_out=$(peers "$f" out →)" "calls_in=$(peers "$f" in ←)"
}

# peers FILE out|in ARROW: "ARROW newest, older", or nothing
peers() {
  awk -v d="$2" -v a="$3" '$2 == d { sub(/^[0-9]+ [a-z]+ /, ""); p[++n] = $0 }
    END { for (i = n; i > 0; i--) s = s (i < n ? ", " : a " ") p[i]; print s }' "$1"
}

case $event in
PreToolUse)
  # Claude Code's own message tool: to a name, "name [ref]", or the address in a message that is being answered
  to=$(printf '%s' "$input" | jq -r 'select(.tool_name == "SendMessage") | .tool_input.to // empty')
  case $to in
  uds:*) to=$(jq -r --arg s "${to#uds:}" 'def plain: sub("^/private/"; "/"); select(.messagingSocketPath? | type == "string" and plain == ($s | plain)) | .name // empty' "${CLAUDE_CONFIG_DIR:-$HOME/.claude}"/sessions/*.json 2>/dev/null | head -n 1) ;;
  *) to=${to% \[*\]} ;;
  esac
  [ -z "$to" ] || input=$(printf '%s' "$input" | jq -c --arg to "$to" '.tool_input.to = $to')
  # targets of herdr calls that reach another agent or pane, e.g. `herdr agent prompt helper "..."`
  targets=$(printf '%s' "$input" | jq -r '(.tool_input.command // "")
    | scan("(?:herdr|HERDR_BIN_PATH)[\"}]*\\s+(?:agent|pane)\\s+(?:prompt|send-keys|send-text|read|run)\\s+[\"'"'"']?([A-Za-z0-9_.:][A-Za-z0-9_.:-]*)")
    | .[0]')
  targets=${to:-$targets}
  [ -n "$targets" ] || exit 0
  snap=$("$herdr" api snapshot 2>/dev/null) || exit 0
  # who TARGET: "pane_id<TAB>label" of the agent with that pane id or name; label is its name, else its workspace label
  who() {
    printf '%s' "$snap" | jq -r --arg t "$1" '.result.snapshot as $s
      | first($s.agents[] | select(.pane_id == $t or .name == $t))
      | [.pane_id, .name // (.workspace_id as $w | first($s.workspaces[] | select(.workspace_id == $w)).label) // .pane_id]
      | @tsv'
  }
  mine=$(who "$me" | cut -f2)
  # messages between agents of herdr-teams, for the team graph
  py="$(dirname "$0")/agent-graph.py"
  [ -n "$mine" ] && [ -f "$py" ] && printf '%s' "$input" | python3 "$py" log "$mine" >/dev/null 2>&1
  printf '%s\n' "$targets" | while read -r t; do
    hit=$(who "$t")
    tp=$(printf '%s' "$hit" | cut -f1)
    tl=$(printf '%s' "$hit" | cut -f2)
    [ "$tp" = "$me" ] && continue
    link "$me" out "${tl:-$t}"
    [ -n "$tp" ] && link "$tp" in "${mine:-$me}"
  done
  ;;
SubagentStart|SubagentStop)
  id=$(printf '%s' "$input" | jq -r '.agent_id // empty')
  type=$(printf '%s' "$input" | jq -r '.agent_type // empty')
  [ -n "$id" ] && [ -n "$type" ] || exit 0 # internal helpers come without agent_type
  # ponytail: a subagent running longer than an hour drops off the list
  f="$dir/subagents-$me"
  { [ -f "$f" ] && awk -v cut="$cut" -v id="$id" '$1 >= cut && $2 != id' "$f"
    if [ "$event" = SubagentStart ]; then echo "$now $id $type"; fi; } > "$f.$$"
  mv "$f.$$" "$f"
  report "$me" "subagents=$(awk '{ t = $0; sub(/^[^ ]+ [^ ]+ /, "", t); if (!n[t]++) o[++k] = t }
    END { for (i = 1; i <= k; i++) s = s (i > 1 ? ", " : "◐ ") o[i] (n[o[i]] > 1 ? " ×" n[o[i]] : ""); print s }' "$f")"
  ;;
esac
exit 0
