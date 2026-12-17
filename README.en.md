# herdr-team

[Русский](README.md) · **English**

A team of Claude Code agents in [herdr](https://herdr.dev), one agent per project. The agents know about each other and forward a task to the project's owner on their own. They split shared work: each agent does its own part and hands off the rest with context. These are separate Claude Code agents, not subagents: the team has one workspace, and each agent has its own tab in it.

You can have several teams. The first member in a team file is its lead: only the lead talks to other teams, through their leads.

The team graph, to the right of the lead, shows who messages whom, inside the team and with other teams. In the herdr sidebar, under each agent, you can see whom it messaged, who messaged it and which subagents it is running right now. Roughly like this:

```
● shop · web · web
  claude
  → bff, orders · ← bff
```

> The agent prompts, the team graph and the script output are in Russian. This README keeps the strings the tools print or match as they are and explains them in English.

## Requirements

- herdr 0.9.3 or newer
- Claude Code
- jq
- Python 3, for the team graph
- Node.js, only for the tests

## Installation

```bash
./install.sh
```

The script:
- copies the `agent-graph.sh` hook and the `agent-graph.py` team graph to `~/.claude/hooks/`;
- registers the hook in `~/.claude/settings.json` for the `PreToolUse` (Bash), `SubagentStart` and `SubagentStop` events, keeping a backup of the file;
- adds rows to the herdr sidebar (`~/.config/herdr/config.toml`) and reloads the config.

Running it again duplicates nothing. Agents started before the installation show their links after a restart.

If `config.toml` already has its own `[ui.sidebar.agents]`, the script leaves it alone. Add the rows by hand:

```toml
[ui.sidebar.agents]
rows = [
  ["state_icon", "machine", "workspace", "tab", "pane"],
  ["agent"],
  ["$branch", "$ctx"],
  ["$subagents"],
  ["$calls_out", "$calls_in"],
]
```

A variant for Claude agents only, with a colored branch: [examples/herdr-config.toml](examples/herdr-config.toml).

## Agent team

Describe the team in a file, one member per line: agent name, project path, what the project is responsible for. The first line is the team lead. A team can have any number of members, see [team.example.txt](team.example.txt):

```
web     ~/shop/web     Next.js frontend: pages, components, API calls
bff     ~/shop/bff     Node.js BFF: the HTTP API the frontend uses
orders  ~/shop/orders  Orders service: order storage and its API for bff
```

Run:

```bash
./herdr-team shop.txt
```

The team gets one workspace named after the team file (`shop`), and each member gets a tab in it with a Claude Code agent. The tab is named after the agent and the pane after the project folder, so the sidebar shows who works where: `shop · web · web`. The workspace is looked up by name, so running the script again adds missing members to the same workspace. Members that are already running are left alone. From then on, write to any agent: it decides on its own whose task it is.

### How agents coordinate

Each agent gets the team roster and the rules in its system prompt (full text, in Russian, in [herdr-team](herdr-team)):

1. Before each task, the agent decides whose project it belongs to. It forwards another project's task to its owner word for word.
2. The agent splits a task that spans several projects. It does its own part and hands the rest to the owners: the contract (endpoints, fields, examples), file paths and what is needed from each of them. If its part depends on someone else's, it asks for that part first.
3. An agent only reads other projects. Only the owning agent may change a project, and such work is never delegated to subagents.
4. If an agent changed an API, shared types or environment variables, it immediately tells those affected.
5. The agent sends the result in one message to whoever is waiting for it. It does not reply to reports and acknowledgements, so that agents don't loop.
6. Only the lead talks to other teams, through their leads. Other members pass such tasks to their lead.

Agents write to each other with `herdr agent prompt <name> "[от web] …"`. The message arrives even if the recipient is busy. The `[от X]` prefix ("from X") tells an agent's message apart from yours.

An example from a test run with three agents. Agent `web` was given the task "Show on the user card how many orders the user has":
1. `web` showed the order count on the card and handed out the rest. It asked `orders` for a `GET /orders?userId=` endpoint and said that `bff` was waiting for the result. It asked `bff` for an `orderCount` field.
2. `orders` built the endpoint and wrote to `bff`.
3. `bff` added the field and replied to `web`.

It all took about a minute, and each agent changed only its own project.

### Permissions

Each agent may write without confirmation only to members of its own team: `Bash(herdr agent prompt <name>:*)` and `Bash(herdr agent wait <name>:*)`. The lead may also write to the leads of other teams and list the teams (`herdr-team --teams`). The permission is passed via `--settings` and applies only to the team's agents. Global settings are not changed. Without this permission, Claude Code asks for confirmation on every message, and in auto mode it blocks them.

> ⚠️ An agent carries out its teammates' messages without your confirmation. A harmful instruction that reaches one agent (for example, from a web page) can spread to the others.

### Files and restarting

The rules are in `~/.local/state/herdr-team/<team>/<name>.md`, the permissions in `<name>.settings.json` next to it, and the team roster in `team.tsv` (other teams learn about this team from it). The team name is the team file name without `.txt`. The message log for the graph is `~/.local/state/herdr-agent-graph/team-<team>.jsonl`.

To restart an agent and keep its conversation, exit it (`/exit`) and run in the same pane:

```bash
herdr agent start web --kind claude --pane "$HERDR_PANE_ID" -- --resume <id> \
  --append-system-prompt-file ~/.local/state/herdr-team/shop/web.md \
  --settings ~/.local/state/herdr-team/shop/web.settings.json
```

Without `--settings` the permissions are lost. Without the rules file, the agent forgets the rules after context compaction.

### Limitations

- An agent gets the team roster at startup. If you add a member, the new agent knows everyone, but the agents already running don't learn about it. To let them know, close them and run `herdr-team` again: the agents start with a clean context.
- Agent names in herdr are shared by all teams: two `web` agents in different teams conflict.
- When a new team starts, the leads of teams already running get permission to write to its lead. In testing, a lead that was already running replied to the new team without a restart. The team list in their prompt goes stale; they get a fresh one from `herdr-team --teams`.
- An agent gets the rules (rule 6 included) at startup. Running `herdr-team` again updates the files, but agents already running see the new rules only after a restart (see [Files and restarting](#files-and-restarting)).

## Multiple teams

Start each team with its own file, in any order:

```bash
herdr-team payments.txt
herdr-team app-shell.txt
```

Each team's lead gets in its prompt the list of the other teams with their leads and members, and this rule:

> Send a task or question for another team to that team's lead and say who is waiting for the result; don't write to its members directly. Carry out a task from another team's lead by these same rules: hand it out to your members and reply to that lead in one message.

The other members are told to pass such tasks to their lead. This way only leads talk between teams, and rule 5 keeps them from looping. The current list of teams:

```bash
herdr-team --teams
```

## Team graph

When `herdr-team` starts a lead, the team graph opens to its right. To open it by hand, from the lead's pane:

```bash
python3 ~/.claude/hooks/agent-graph.py open --team payments
```

```
 ◆ herdr · payments                                   11:04:11
                      ╭──────────────────────────────╮
                      │ pay-lead          работает ⠦ │
                      │ запуск dev-окружения         │
                      │ ⇡3 ⇣2                        │
                      ╰──────────────────────────────╯   ╭─ ◇ app-shell ─────────╮
                     ⡰⠁   «Сделай роут /payments…» ●∙∙∙  │ shell-lead          ✓ │
                   ⡰⠁                    ⠑⢄              │ ⇡1 ⇣1  другая команда │
   ╭───────────────────────╮        ╭───────────────────────╮
   │ pay-bff      готово ✓ │        │ pay-web    работает ⠼ │
   ╰───────────────────────╯        ╰───────────────────────╯
 ── сообщения ──────────────────────────────────────── ↑↓ · Enter · q
 11:03:34  pay-lead ━▶ shell-lead  Сделай роут /payments…
```

In this example, `pay-lead` is starting the dev environment and has asked `shell-lead` to "Make a /payments route…". The labels read: `работает` = working, `готово` = done, `другая команда` = another team, `сообщения` = messages.

- Nodes are the team's members, with the lead on top. Another team this team has talked to is a single node with that team's name, off to the side; the other team's graph shows this team the same way. After an hour without messages, the other team's node disappears (its messages stay in the feed) and comes back with the next message.
- Agent state: a spinner and a shimmering border mean working (`работает`), blinking red means waiting for a decision (`ждёт решения`), ✓ means done (`готово`), ○ means idle (`свободен`), a dashed border means not running (`не запущен`).
- Under the agent's task are its branch (`⎇ main`) and a bar showing how full its context is (`▰▰▰▱▱ 52%`: green, yellow, orange, red near 90%). The percentage comes from the status line that `herdr-team` sets up for each agent of the team. Until that status line is working (the agent was started before it), the graph takes the branch from git and the context size from the transcript, divided by the model's window as already reported by any status line (`~/.local/state/herdr-agent-graph/windows.json`): `≈28%`. If the window is not known yet, it shows tokens (`контекст ≈101k`, "context ≈101k"). The agent's status line shows the same: `⎇ main · ◑ 52% · Opus`.
- Each message travels as a dot from sender to recipient, with the first words of its text; a link gets brighter the more often it is used.
- At the bottom is the message feed: `↑↓` to select, `Enter` to read in full, `Esc` to go back, `q` to quit.

The same hook writes the messages to the log, only for messages between agents of herdr-team teams. A message to another team goes into the logs of both teams. The hook logs the send attempt, so the graph counts the same text repeated within 90 seconds as one message.

## Sidebar

The `agent-graph.sh` hook writes three values to the herdr pane metadata, and the `rows` lines show them under the agent:

| Row | Meaning |
|---|---|
| `⎇ main` · `◑ 52%` | the branch the team agent works in and how full its context is (from the status line, see [Team graph](#team-graph)) |
| `◐ Explore ×2, Plan` | subagents currently running under the agent |
| `→ bff, orders` | whom the agent wrote to via herdr in the last hour |
| `← web` | who wrote to it |

A link counts when an agent addresses another agent or its pane: `herdr agent prompt`, `herdr pane send-text`, `send-keys`, `read`, `run`. The values last an hour and are cleared when the herdr server restarts. The rows are visible in the expanded sidebar.

Hook limitations:
- The arrow is set before the command runs, so a blocked send also produces it.
- A row is cut to 80 characters.
- If two hooks update the same pane at the same time, one write can be lost.

## Tests

```bash
node --test
```
