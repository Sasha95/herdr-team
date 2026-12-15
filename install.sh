#!/bin/sh
# Installs the agent-graph hook into Claude Code and its sidebar rows into Herdr.
# Safe to run again: whatever is already in place is left alone.
set -e
cd "$(dirname "$0")"
herdr=${HERDR_BIN_PATH:-herdr}
for c in "$herdr" jq; do
  command -v "$c" >/dev/null || { echo "install: не найден $c" >&2; exit 1; }
done

# 1. the hook script and the team graph it logs for
mkdir -p "$HOME/.claude/hooks"
cp agent-graph.sh agent-graph.py "$HOME/.claude/hooks/"
echo "хук: ~/.claude/hooks/agent-graph.sh, граф команды: ~/.claude/hooks/agent-graph.py"

# 2. Claude Code runs it on PreToolUse (Bash), SubagentStart and SubagentStop
settings=$HOME/.claude/settings.json
[ -f "$settings" ] || echo '{}' > "$settings"
new=$(jq --arg cmd "sh '$HOME/.claude/hooks/agent-graph.sh'" '
  def add(ev; entry):
    if any(.hooks[ev][]?.hooks[]?; .command | tostring | contains("agent-graph.sh")) then .
    else .hooks[ev] += [entry + {hooks: [{type: "command", command: $cmd, timeout: 5}]}] end;
  add("PreToolUse"; {matcher: "Bash"}) | add("SubagentStart"; {}) | add("SubagentStop"; {})' "$settings")
if [ "$new" = "$(jq . "$settings")" ]; then
  echo "Claude Code: хук уже подключён в ~/.claude/settings.json"
else
  cp "$settings" "$settings.bak-herdr-team"
  printf '%s\n' "$new" > "$settings"
  echo "Claude Code: хук подключён в ~/.claude/settings.json (копия: settings.json.bak-herdr-team)"
fi

# 3. Herdr shows the hook's tokens as rows under every agent in the sidebar
conf=${XDG_CONFIG_HOME:-$HOME/.config}/herdr/config.toml
if grep -q 'calls_out' "$conf" 2>/dev/null; then
  echo "herdr: строки в сайдбаре уже настроены"
elif grep -q '^\[ui\.sidebar\.agents\]' "$conf" 2>/dev/null; then
  echo "herdr: в $conf уже есть [ui.sidebar.agents], добавь в rows строки из README вручную"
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
    echo "herdr: строки добавлены в $conf"
  else
    if [ "$had" = 1 ]; then mv "$conf.bak-herdr-team" "$conf"; else rm "$conf"; fi
    echo "herdr: config check не принял новые строки, $conf оставлен как был; добавь их вручную (см. README)" >&2
  fi
fi
"$herdr" server reload-config >/dev/null 2>&1 || true
echo "Готово. Агенты, запущенные до установки, начнут показывать связи после перезапуска."
