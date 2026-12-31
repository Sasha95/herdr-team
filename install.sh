#!/bin/sh
# Installs the agent-graph hook into Claude Code, its sidebar rows and the diff window into Herdr.
# Safe to run again: whatever is already in place is left alone.
set -e
cd "$(dirname "$0")"
herdr=${HERDR_BIN_PATH:-herdr}
for c in "$herdr" jq; do
  command -v "$c" >/dev/null || { echo "install: $c not found" >&2; exit 1; }
done

# 1. the hook script and the team graph it logs for
mkdir -p "$HOME/.claude/hooks"
cp agent-graph.sh agent-graph.py team-schedule.py "$HOME/.claude/hooks/"
echo "hook: ~/.claude/hooks/agent-graph.sh, team graph: ~/.claude/hooks/agent-graph.py, schedule: ~/.claude/hooks/team-schedule.py"

# 2. Claude Code runs it on PreToolUse (Bash and SendMessage), SubagentStart and SubagentStop
settings=$HOME/.claude/settings.json
[ -f "$settings" ] || echo '{}' > "$settings"
new=$(jq --arg cmd "sh '$HOME/.claude/hooks/agent-graph.sh'" '
  def add(ev; entry):
    if any(.hooks[ev][]? | select(.matcher // "" | . == "" or contains(entry.matcher // "")) | .hooks[]?; .command | tostring | contains("agent-graph.sh")) then .
    else .hooks[ev] += [entry + {hooks: [{type: "command", command: $cmd, timeout: 5}]}] end;
  add("PreToolUse"; {matcher: "Bash"}) | add("PreToolUse"; {matcher: "SendMessage"}) | add("SubagentStart"; {}) | add("SubagentStop"; {})' "$settings")
if [ "$new" = "$(jq . "$settings")" ]; then
  echo "Claude Code: hook already registered in ~/.claude/settings.json"
else
  cp "$settings" "$settings.bak-herdr-team"
  printf '%s\n' "$new" > "$settings"
  echo "Claude Code: hook registered in ~/.claude/settings.json (backup: settings.json.bak-herdr-team)"
fi

# 3. Herdr shows the hook's tokens as rows under every agent in the sidebar
conf=${XDG_CONFIG_HOME:-$HOME/.config}/herdr/config.toml
if grep -q 'calls_out' "$conf" 2>/dev/null; then
  echo "herdr: sidebar rows already configured"
elif grep -q '^\[ui\.sidebar\.agents\]' "$conf" 2>/dev/null; then
  echo "herdr: $conf already has [ui.sidebar.agents], add the rows from the README by hand"
else
  mkdir -p "$(dirname "$conf")"
  had=0
  if [ -f "$conf" ]; then had=1; cp "$conf" "$conf.bak-herdr-team"; fi
  cat >> "$conf" <<'EOF'

[ui.sidebar.agents]
rows = [
  ["state_icon", "machine", "workspace", "tab", "pane"],
  ["agent"],
  ["$branch", "$ctx"],
  ["$subagents"],
  ["$calls_out", "$calls_in"],
]
EOF
  if "$herdr" config check >/dev/null 2>&1; then
    echo "herdr: rows added to $conf"
  else
    if [ "$had" = 1 ]; then mv "$conf.bak-herdr-team" "$conf"; else rm "$conf"; fi
    echo "herdr: config check rejected the new rows, $conf left unchanged; add them by hand (see README)" >&2
  fi
fi
"$herdr" server reload-config >/dev/null 2>&1 || true

# 4. the window with an agent's git diff, which the team graph opens; Herdr runs it from this folder
if "$herdr" plugin link "$PWD/diff-window" >/dev/null 2>&1; then
  echo "diff window: linked to herdr from $PWD/diff-window"
else
  echo "diff window: herdr did not link it, see: $herdr plugin link '$PWD/diff-window'" >&2
fi
command -v hunk >/dev/null || echo "diff window: Hunk shows the changes in it, install it: brew install hunk (or npm install -g hunkdiff)"
echo "Done. Agents started before the installation will show their links after a restart."
