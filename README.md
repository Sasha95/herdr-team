# herdr-team

A team of Claude Code agents in [herdr](https://herdr.dev), one agent per project. The agents know about each other and forward a task to the project's owner on their own. They split shared work: each agent does its own part and hands off the rest with context. These are separate Claude Code agents, not subagents: the team has one workspace, and each agent has its own tab in it.

You can have several teams. The first member in a team file is its lead: only the lead talks to other teams, through their leads.

When a member finishes a task, it writes a summary to the team journal and its session is cleared, so old context does not eat your limits. You report a bug to the lead: it finds the task in the journal and hands the fix to the agent who did it.

The team graph, to the right of the lead, shows who waits for whom, inside the team and with other teams, and how much each agent has changed. Click an agent and press `d`: its git diff opens in a window over the graph, with the agent's own explanations next to the code. Write comments there, and the agent gets them all in one message. In the herdr sidebar, under each agent, you can see whom it messaged, who messaged it and which subagents it is running right now. Roughly like this:

```
● app · web · web
  claude
  → api, worker · ← api
```

## Requirements

- herdr 0.9.3 or newer
- Claude Code 2.1.145 or newer, for [native messages](#native-messages-to-try-out) 2.1.224 or newer
- jq
- Python 3, for the team graph and the schedule
- [Hunk](https://github.com/modem-dev/hunk), for the window with an agent's git diff: `brew install hunk`
- Node.js, only for the tests

## Installation

```bash
./install.sh
```

The script:
- copies the `agent-graph.sh` hook, the `agent-graph.py` team graph and the `team-schedule.py` [schedule](#schedule) to `~/.claude/hooks/`;
- registers the hook in `~/.claude/settings.json` for the `PreToolUse` (Bash and SendMessage), `SubagentStart` and `SubagentStop` events, keeping a backup of the file;
- adds rows to the herdr sidebar (`~/.config/herdr/config.toml`) and reloads the config;
- links the `diff-window` folder to herdr as a plugin: the window with an agent's git diff. Herdr runs it from this folder, so after moving the repository run the script again.

To call `herdr-team` from any folder, as the examples below do, link it into a folder of your `PATH`:

```bash
ln -s "$PWD/herdr-team" ~/.local/bin/herdr-team
```

Running `install.sh` again duplicates nothing. Agents started before the installation show their links after a restart.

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

## Commands and settings

| Command | What it does |
|---|---|
| `herdr-team app.txt` | starts the [team](#agent-team) from its file, or adds the members that are not running |
| `herdr-team` | starts the team of this folder and goes to its lead |
| `herdr-team --teams` | all teams started on this computer, see [Multiple teams](#multiple-teams) |
| `herdr-team --journal app [word]` | [finished tasks](#journal-and-clean-sessions): the latest 20, or all that mention the word |
| `herdr-team --session <id> [word]` | an old session from a journal, in short or the parts with the word |
| `herdr-team --clear app web` | has `web` write down what is open, then clears its session |
| `herdr-team --jobs app` | [jobs](#jobs-one-step-after-another) and where they are |
| `herdr-team --stop-job app 3` | stops job 3 |
| `herdr-team --problems app` | [serious problems](#problems-you-see-only-the-serious-ones): open ones and the latest solved |
| `herdr-team --schedule app` | the [schedule](#schedule), mistakes in it, and what was given last |

The agents run these themselves, you normally don't need them:

| Command | What it does |
|---|---|
| `herdr-team --done app web "summary"` | records a finished task, if the [check](#the-check-of-a-project) passes. `--step 3`: it was the step of job 3 (`--step none`: it was something else, the step stays open). `--unchecked "why"`: the check fails, but not because of this task. `--open`: unfinished work, before a clearing |
| `herdr-team --job app web "title" api "task" worker "task"` | starts a job; only the lead, here `web`, may |
| `herdr-team --serious app web "text"` | reports a serious problem to you |
| `herdr-team --solved app web 3 "how"` | closes serious problem 3 |

`--comments` and `--hook-…` are only for the diff window and the hooks.

What you can write besides the members themselves:

| Where | What |
|---|---|
| `check:` under a member in the team file | [what has to pass](#the-check-of-a-project) before its task counts as finished |
| `messages: native` under a member | [native messages](#native-messages-to-try-out) |
| `use:` under a member, or above the first one for all | [extensions](#extensions-your-own-rules): your own rules, permissions, skills and hooks |
| `app.schedule.txt` next to `app.txt` | the [schedule](#schedule) |

In all these files a line that starts with `#` is a comment.

Environment variables, all optional:

| Variable | What it does |
|---|---|
| `HERDR_TEAM_REMIND=0` | the graph sends no [reminders](#reminders) |
| `HERDR_TEAM_DIFF` | another viewer for the [git diff](#git-diff-of-an-agent) |
| `HERDR_TEAM_TYPING_WAIT` | how many seconds an agent's message waits while you are typing to the recipient, 300 by default. Keep it below 330, where Claude Code stops the hook that waits |
| `HERDR_BIN_PATH` | where `herdr` is, if not in `PATH` |
| `XDG_STATE_HOME`, `XDG_CONFIG_HOME`, `CLAUDE_CONFIG_DIR` | other folders instead of `~/.local/state`, `~/.config` and, for the old sessions, `~/.claude` |

## Agent team

Describe the team in a file, one member per line: agent name, project path, what the project is responsible for. The first line is the team lead. A team can have any number of members, see [team.example.txt](team.example.txt):

```
web     ~/app/web     Next.js frontend: pages, components, API calls
api     ~/app/api     Node.js API: the HTTP API the frontend uses
worker  ~/app/worker  Background jobs: queues, scheduled tasks, emails
```

Run:

```bash
./herdr-team app.txt
```

The team gets one workspace named after the team file (`app`), and each member gets a tab in it with a Claude Code agent. The tab is named after the agent and the pane after the project folder, so the sidebar shows who works where: `app · web · web`. The workspace is looked up by name, so running the script again adds missing members to the same workspace. Members that are already running are left alone. From then on, write to any agent: it decides on its own whose task it is.

To start a team from its folder, run `herdr-team` there without a file:

```bash
cd ~/cards && herdr-team
```

It shows the lead with the graph right away, while all the agents start at the same time. What came of each start is in `~/.local/state/herdr-team/TEAM/start.log`. The team is looked up in this order:
1. a team file named after the folder: `~/cards/cards.txt`;
2. a team started before whose lead has its project in this folder;
3. a team started before with all its projects inside this folder.

If herdr is not running, it is started. If there is no team here, the exit status is 3, so you can make one command for any folder. For example, for zsh, where `claude-here` is what you use for a single project:

```zsh
hdev() { herdr-team; [ $? = 3 ] && claude-here }
```

The lead goes on with its latest conversation, the members start clean and know their work from the journal.

### How agents coordinate

Each agent gets the team roster and the rules in its system prompt (full text in [herdr-team](herdr-team)):

1. Before each task, the agent decides whose project it belongs to. It forwards another project's task to its owner word for word.
2. The agent splits a task that spans several projects. It does its own part and hands the rest to the owners: the contract (endpoints, fields, examples), file paths and what is needed from each of them. If its part depends on someone else's, it asks for that part first.
3. An agent only reads other projects. Only the owning agent may change a project, and such work is never delegated to subagents.
4. If an agent changed an API, shared types or environment variables, it immediately tells those affected.
5. The agent sends the result in one message to whoever is waiting for it. It does not reply to reports and acknowledgements, so that agents don't loop.
6. Only the lead talks to other teams, through their leads. Other members pass such tasks to their lead.
7. A finished task goes to the team journal once the [check](#the-check-of-a-project) of the project has passed, see [Journal and clean sessions](#journal-and-clean-sessions).
8. Finished work is continued from its journal entry. If that is not enough, or the first fix didn't work, the agent reads the old session instead of guessing.
9. The lead takes your bug reports, finds the work in the journal and forwards the problem to the agent who did it.
10. Work that goes from one agent to the next is started by the lead as a job, see [Jobs](#jobs-one-step-after-another). How to run one is not in the prompt but in a [skill](https://code.claude.com/docs/en/skills), `herdr-team:job`: Claude Code loads its text only when the lead uses it, and only the lead has it.
11. Before a new task, the lead always writes in a line or two how it understood it, so you see a mistake at once. It looks for answers in the code, the journal and with the members. It asks you only what would be costly to guess wrong: all at once, as many questions as it takes, each with a suggested answer. If there is nothing to ask, it starts without waiting for you.

Before an agent says that a task is done, it also tries it live, see [Live check](#live-check).

The agents also know where this README is and may read it without asking you. So you can ask any of them how something works here, or tell it what you want: "run the tests every evening", "all agents should write commit messages in English". It finds the section, and changes the team file, the schedule or an extension for you. The README itself is not in the prompt, only its path and a list of what it covers.

Agents write to each other with `herdr agent prompt <name> "[from web] …"`. The message arrives even if the recipient is busy. The `[from X]` prefix tells an agent's message apart from yours. An agent that waits for an answer writes `[from X, reply needed]`: from this the graph knows who waits for whom.

While you are typing in an agent's pane, nothing is typed into it. A message from another agent waits until you have sent yours: the sender's command pauses for up to five minutes, then it is refused and the sender sends it again later. A job message, or one the agent could not take, comes with your message instead, or by itself once you have deleted your text. Scheduled tasks and reminders wait too, and the `/clear` after a finished task is skipped: the agent keeps its context. herdr-team reads the input box through the team graph, so this needs the graph installed by `./install.sh`.

A command you have started with `!` counts as your text: a message added to it would run in the shell.

The same goes for an open question of Claude Code (a choice, a permission, a plan to approve): a message typed there would answer it instead of you. herdr usually reports such an agent as blocked, but not always, so herdr-team looks at the screen too. A menu such as `/config` or the transcript (`Ctrl+O`) holds messages as well: whenever the input box is not on the screen, they wait until it is back.

An example with three agents. Agent `web` was given the task "Let users export their data to CSV":
1. `web` added an Export button and handed out the rest. It asked `worker` for a job that builds the CSV file and said that `api` was waiting for the result. It asked `api` for a `POST /exports` endpoint that starts the job.
2. `worker` added the job and wrote to `api`.
3. `api` added the endpoint and replied to `web`.

Each agent changes only its own project.

### Live check

Tests and a build can pass while the page is broken. So when a change can be seen in the running project, the agent starts the project and tries it the way you would, before it says that the task is done. The result says what it tried and what it could not try.

- **How to start and sign in** is in a skill of the project, `.claude/skills/live-check/SKILL.md`. The agent writes it the first time and tells you, so you can look it over. **What to try** is not in it: the agent works that out from each task.
- **A project without a sign-in** needs no login, and the agent does not ask about it.
- **A test login** you give once, to the agent of the project: "the test login is …, the password is …". It keeps them in `test-login.local` in the project folder, adds that file to `.gitignore` and uses it from then on. The skill names only the file. The password is stored there as plain text and stays in the conversation where you typed it, so give only a test account, never a real one.
- It checks only a local or test environment, never production. Trying a page needs a browser the agent can use, such as Playwright in the project or Claude in Chrome. Without one it says that the page was not checked live.

This is a rule for the agent. The script does not enforce it, unlike the [check of a project](#the-check-of-a-project).

### Jobs: one step after another

When each agent builds on the result of the one before, the lead starts a job: all the steps in order, with a task for each agent. You don't have to ask for it, just describe what you want.

```bash
herdr-team --job app web "Export to CSV" worker "Job that builds the CSV" api "POST /exports that starts the job"
```

1. The first agent gets its step. The others don't start yet.
2. When the agent says it is done, the script runs the [check of its project](#the-check-of-a-project). If the check fails, nothing is recorded, the agent gets the output, fixes the problem and tries again. The next agent keeps waiting.
3. When the check passes, the step goes to the journal, the lead gets a report, and the next agent gets its step together with what was done before. Nobody has to remember to hand it over.
4. After the last step the lead checks the whole: does it do what you asked, do the parts fit together, does it work from one end to the other. What is wrong goes back to the agent whose part it is. If the lead itself has the last step, it does both in one go.
5. You get the final result from the lead. You don't review the steps in between.

If an agent can't take its step at that moment (it waits for your decision or is not running), it gets it when its next turn ends. After a clearing the new session knows its step too.

```bash
herdr-team --jobs app         # ✓ finished, ▶ in progress, ○ not started
herdr-team --stop-job app 3   # the next steps don't start, the agent at work is told to stop
```

The steps of a job go strictly one after another. The lead hands out independent parts by ordinary messages, so they run at the same time. The messages of a job are sent by the script, so the graph does not draw them as arrows; finished steps are in its feed. The jobs are kept in `~/.local/state/herdr-team/<team>/jobs/`.

### The check of a project

A task counts as finished only when the check of the project passes, a step of a job or an ordinary task. The agent records it, the script runs the check, and only then the task goes to the journal. If the check fails, nothing is recorded: the agent gets the output, fixes the problem and tries again.

The check is the `test` and `build` scripts of the project's `package.json`, those that are there. For any other project, or to run something else, write it in the team file under the member (`none` turns the check off) and run `herdr-team` with that file again:

```
api     ~/app/api     Node.js API: the HTTP API the frontend uses
  check: npm run lint && npm test
worker  ~/app/worker  Background jobs: queues, scheduled tasks, emails
  check: make test
```

It runs in the member's folder with `CI=true`; exit status 0 means it passed. A project with no `package.json` scripts and no `check:` line has no automatic check, only the agent's own word. A check has to fit into 10 minutes, the longest that Claude Code lets a command run by default.

A task that changes no files, such as a question about the code, does not wait for the check again: it is skipped while the files are the same as when it passed, committed or not. Files that git ignores don't count, and in a folder without git the check runs every time. A step of a job is always checked.

**If an agent can't fix it**, the lead is told after every third failed check, with the end of the output, and helps: explains, or has another agent fix the cause. If the team can't solve it, it becomes a [serious problem](#problems-you-see-only-the-serious-ones) and reaches you. Until then a job stands still.

If the check fails for a reason that has nothing to do with the task, for example it failed before it, the agent can record the task with that reason. The journal entry says so and the lead is told. A step of a job can't be recorded this way.

The checks from the team file are kept in `checks.tsv` in the team's folder, the output of an agent's last check in `<name>.check.log` next to it.

### An agent that has stopped

You don't have to watch whether somebody stands still:

- **In the middle of a job step.** An agent that ends its turn without recording its step is asked once to finish it or to say what is missing. If it stops again, the lead gets its last words and helps. The lead is told three times per step at most. Nothing of this happens when the reason is known: the agent waits for another agent's answer, for your decision or for a command that is still running, or you have just written to it yourself.
- **On an error of the Claude API.** Claude Code first tries again by itself for some minutes. If that doesn't help, the turn ends and the lead is told: it tells the agent to go on. The error comes to you as a [serious problem](#problems-you-see-only-the-serious-ones) if only you can help (the login, the account, the model), if it is the lead that has stopped, or if it is the third in a row. That problem closes by itself when the agent works again. A [usage limit](#usage-limits) is not such an error.

### Problems: you see only the serious ones

Before asking anyone, an agent decides how serious the problem is:

| Level | What it is | Who decides |
|---|---|---|
| small | the agent can fix it, or any sensible choice will do | the agent itself; the choice is named in the result |
| medium | the agent can't solve it alone, or it concerns other projects | the lead, by an ordinary message; you read about it in the final result |
| serious | data may be lost, something can't be undone, secrets, money, production, an access only you have, the task has to be changed, or the team has tried and can't solve it | you |

For a serious one the agent runs `herdr-team --serious`. herdr plays a sound, and the first line of the problem stays in red at the top of the team graph until it is solved; a click opens it in full. The agent is shown as `needs input` and waits. Answer it in its pane or with `m` in the graph. The lead is told too and helps if it can. A member goes to you directly only when it is urgent, otherwise through the lead. If an agent asks back at once about what you have just written to it, it does so in its pane, without the alarm.

A [check](#the-check-of-a-project) that keeps failing goes the same way: first the agent, after three failures the lead, and you only if the team can't solve it.

```bash
herdr-team --problems app                      # what waits for you, and the latest ten solved
herdr-team --solved app web 3 "key revoked"    # agents do it themselves after your answer
```

herdr can show the first line in a pop-up too: set `delivery` under `[ui.toast]` in its `config.toml` to `"herdr"` (inside its window) or `"system"` (a notification of the system); by default it is off. Without an open herdr window there is no sound, only the line in the graph. Questions of Claude Code itself, such as a permission for a command, still come to you as before. The level is the agent's own judgment, by the rules in its prompt. The problems are kept in `~/.local/state/herdr-team/<team>/problems/`.

### Journal and clean sessions

A long session is expensive: Claude Code sends the whole conversation with every request. So a member starts each task with a clean context:

1. The task is done, its result is sent, nothing is left to wait for, the [check](#the-check-of-a-project) passes. The agent records up to ten lines: what was asked, what it did and why, files, contracts, how it was checked, what is left, and a line for each of the main files. The entry also keeps the branch and the session ID.
2. When the turn ends, a `Stop` hook sends `/clear` to the agent. The next session starts with the summary of its previous task.
3. You find a bug and write to the lead. The lead looks it up in the journal and forwards your words, the summary and the session ID to the agent.
4. The agent starts from the summary. If it doesn't understand the problem or its fix didn't work, it reads the old session by its ID: the whole conversation in short, or only the parts with a given word. The old context is not loaded back.

The lead's session is not cleared after a task. It collects the context of all tasks, so clear it yourself from time to time.

**Clearing any agent yourself.** Pick it in the [team graph](#team-graph) and press `c`, then `Enter` in the window that asks if you are sure, at any time (or run `herdr-team --clear app web`). The agent first writes down in the journal what is open, who does what, what is decided and what comes next, then its session is cleared and the new one starts with that entry; the lead also gets the latest entries of the whole team. An agent in the middle of a task stops it. After the clearing it does not go on by itself: write to it. If it was waiting for a reply, the graph still shows that, and the reply reaches the new session.

**Compaction.** When Claude Code compacts the context of an agent by itself or on `/compact`, a hook puts the summary that Claude Code has written into the journal, so nothing depends on the agent remembering to do it. Such entries, like those before a manual clearing, are marked `not finished`.

You can read the journal too:

```bash
herdr-team --journal app            # the latest 20 tasks
herdr-team --journal app export     # all tasks that mention "export"
herdr-team --session <id> export    # what the old session says about it
herdr-team --clear app web          # have web write down what is open, then clear its session
```

A session is not cleared if:
- the agent ended its turn without recording a task: it waits for another agent or for you, or the check has failed;
- a new message came after the record, or the agent went on working;
- a command it started is still running in the background (this does not stop a clearing you have asked for).

Claude Code deletes old sessions, after 30 days by default (`cleanupPeriodDays`). The summary stays in the journal. `--session` opens only sessions from the journals.

### Schedule

Agents can get tasks without you: by the clock, or when there are new commits in a teammate's project. Write them to `app.schedule.txt` next to the team file `app.txt`, one per line: agent, when, task.

```
web     daily 09:00     Run npm audit and fix what is safe to fix
api     mon-fri 18:00   Run all the tests, find out why the failed ones fail
worker  every 2h        Look for new errors in logs/worker.log
web     commit api      Check that the frontend still calls the API the way it works now
```

| When | Meaning |
|---|---|
| `every 30m`, `every 2h` | again and again, `5m` is the shortest. If the time has run out while the team was closed, soon after it starts |
| `daily 09:00`, `mon-fri 09:00`, `mon,thu 09:00` | at this time. If the computer was asleep or the team closed, later on the same day |
| `commit api` | new commits, pulls or merges on any branch that change something in the folder of `api`'s project, whoever made them, once `api` is not working any more. The message lists them. At most six times an hour, and two agents can't wait for each other's commits |

`herdr-team` starts a small background process with the team. It uses no tokens itself: it only sends the agent a message that starts with `[scheduled task, …]`. A task waits until its agent is free, and however often it came due meanwhile, it is given once. Edits of the file work at once, and a new line counts from the moment it appears. Delete the file to stop everything. The process also ends when no agent of the team has run for five minutes.

```bash
herdr-team --schedule app    # the tasks, when each was last given and what it waits for, mistakes in the file
```

This command also starts the process if the team is running without it, for example when you have just written the first schedule. What was given and when is in `~/.local/state/herdr-team/app/schedule.log`.

An agent that has ended its turn counts as free, even if it waits for another agent or for your answer in the chat: a scheduled task can reach it in the middle of other work. The message tells it not to record the task then, so that its session is not cleared.

> ⚠️ A scheduled task is carried out without you, with the permissions the agent has, and uses your limits each time. Whoever can change the file can give your agents tasks: the agents themselves too, and, if you keep it in a shared repository, everyone who commits there.

To start the next agent when another one finishes its part of a task, no schedule is needed: the agents hand work over themselves.

### Native messages, to try out

Claude Code can pass messages between its sessions by itself, with its `SendMessage` tool. The agents don't use it for each other unless you turn it on. To try it on two agents, add a line under each of them in the team file, run `herdr-team` with that file again and [restart](#files-and-restarting) the two:

```
web     ~/app/web     Next.js frontend: pages, components, API calls
  messages: native
api     ~/app/api     Node.js API: the HTTP API the frontend uses
  messages: native
worker  ~/app/worker  Background jobs: queues, scheduled tasks, emails
```

- Such a message does not go through the input box. It comes at once even while you are typing there, your text stays as it is, and the sender doesn't have to wait. If Claude Code is asking you something, the question stays open and the message comes after your answer.
- An agent with this line writes that way to everybody. The others get these messages too and can answer them. If an agent can't be reached, the sender falls back on `herdr agent prompt`: for example, one that was started without `--name`, by an older herdr-team.
- The graph, the reminders, the journal and the jobs work as before. What herdr-team sends itself (the steps of a job, scheduled tasks, reminders, `m` in the graph) still goes through herdr.
- Claude Code holds a message between an agent that skips all permission questions (`bypassPermissions`) and one that doesn't: it asks you in the recipient's pane and drops the message after five minutes without an answer.

To go back, delete the lines, run `herdr-team` with the file and restart the two agents.

### Extensions: your own rules

Rules of your own don't go into herdr-team itself: an update would overwrite them. Put them in an extension and turn it on in the team file.

The simplest extension is one text file, for example `~/.config/herdr-team/extensions/commits.md`:

```
Write commit messages in English, one line, with the ticket number from the branch name.
```

Turn it on with `use:`. Above the first member it is for the whole team, under a member only for that one. List several with commas:

```
use: commits
web     ~/app/web     Next.js frontend: pages, components, API calls
  use: design, deploy-log
api     ~/app/api     Node.js API: the HTTP API the frontend uses
```

If rules are not enough, make a folder instead of a file. Every part is optional:

| In `extensions/deploy-log/` | What it does |
|---|---|
| `rules.md` | added to the end of the agent's system prompt, so it always applies. Where it differs from the team rules, the agent is told to follow yours |
| `permissions.json` | what the agent may do without asking you, has to ask about, or may not do, in the [format of Claude Code](https://code.claude.com/docs/en/permissions): `{"allow": ["Bash(tail:*)"], "ask": [], "deny": []}` |
| `skills/`, `hooks/hooks.json`, `agents/`, `.mcp.json`, ... | the parts of an ordinary [Claude Code plugin](https://code.claude.com/docs/en/plugins-reference): skills load only when they are needed, hooks run a script of yours on an event |

- **Where they are looked for:** first in `extensions/` next to the team file, then in `~/.config/herdr-team/extensions/`, for all your teams.
- **After a change** in an extension or a `use:` line, run `herdr-team` with the team file again and [restart](#files-and-restarting) the agents it concerns.
- **With a mistake** (no such extension, nothing in it, a broken `permissions.json`) the team does not start, and the message says what is wrong.
- Everything in `rules.md` goes with each request of the agent. Keep it short and put long instructions in a skill.

> ⚠️ An extension can give an agent permissions and run scripts on your computer. Turn on only those you have read, also when they come with a shared repository.

### Permissions

Each agent may write without confirmation only to members of its own team: `Bash(herdr agent prompt <name>:*)` and `Bash(herdr agent wait <name>:*)`. It may also record its own tasks, report serious problems, read the journal of its team, the sessions named in the journals and this README. The lead may also write to the leads of other teams, list the teams (`herdr-team --teams`), and start and stop jobs. A permission rule for `SendMessage` can't name the recipient, so there a hook gives the permission, for messages to the same agents only. An agent that records a task runs the check of its project without confirmation: the command comes from your team file or from the project's `package.json`, never from another agent's message. The permission is passed via `--settings` and applies only to the team's agents. Global settings are not changed. Without this permission, Claude Code asks for confirmation on every message, and in auto mode it blocks them.

In auto mode Claude Code also looks at who asks for something risky. In testing, an agent could not delete a branch or a folder that git ignores, or run `git push --force`, when a teammate passed your request on, however the message was sent. It could when you wrote the request to that agent yourself. An ordinary push went through either way.

> ⚠️ An agent carries out its teammates' messages without your confirmation. A harmful instruction that reaches one agent (for example, from a web page) can spread to the others.

### Files and restarting

The rules are in `~/.local/state/herdr-team/<team>/<name>.md`, the skills of the lead in `lead-skills/` next to it, the permissions and hooks in `<name>.settings.json` next to it, the journal in `journal.jsonl`, when each scheduled task was last given in `schedule.json`, and the team roster in `team.tsv` (other teams learn about this team from it). The team name is the team file name without `.txt`. The message log for the graph is `~/.local/state/herdr-agent-graph/team-<team>.jsonl`.

To restart an agent and keep its conversation, exit it (`/exit`) and run in the same pane:

```bash
herdr agent start web --kind claude --pane "$HERDR_PANE_ID" -- --name web --resume <id> \
  --append-system-prompt-file ~/.local/state/herdr-team/app/web.md \
  --settings ~/.local/state/herdr-team/app/web.settings.json \
  --plugin-dir ~/.local/state/herdr-team/app/lead-skills
```

The last line is only for the lead: without it the lead has no skill for jobs. For each [extension](#extensions-your-own-rules) of the agent with skills, hooks or other parts of a plugin, add `--plugin-dir` with its folder; they are listed in `extensions.tsv` in the team's folder (`*` is the whole team).

Without `--settings` the permissions are lost and the session is no longer cleared. Without the rules file, the agent forgets the rules after context compaction.

### Limitations

- An agent gets the team roster at startup. If you add a member, the new agent knows everyone, but the agents already running don't learn about it. To let them know, close them and run `herdr-team` again: the agents start with a clean context.
- Agent names in herdr are shared by all teams: two `web` agents in different teams conflict.
- The pause while you are typing, the arrows in the graph, the permissions and the clearing after a finished task all hang on the Bash tool (for [native messages](#native-messages-to-try-out), on `SendMessage`). A plugin with its own tool for running commands, such as `ctx_execute` in [context-mode](https://github.com/mksglu/context-mode), goes around them, so the rules tell the agents to run `herdr` and `herdr-team` only with Bash. It is a rule, not a lock.
- When a new team starts, the leads of teams already running get permission to write to its lead. In testing, a lead that was already running replied to the new team without a restart. The team list in their prompt goes stale; they get a fresh one from `herdr-team --teams`.
- After an update of herdr-team, run `./install.sh`, then `herdr-team` again, and restart the graph and the agents (the schedule: move its file away, wait half a minute, put it back and run `herdr-team --schedule`): those already running keep their old rules, hooks and status line.
- herdr-team looks at the agent's input box just before it types into it. A key you press in that same instant can still land in the middle of a message.
- An agent gets the rules at startup. Running `herdr-team` again updates the files, but agents already running see the new rules only after a restart (see [Files and restarting](#files-and-restarting)).

## Multiple teams

Start each team with its own file, in any order:

```bash
herdr-team search.txt
herdr-team shell.txt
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
python3 ~/.claude/hooks/agent-graph.py open --team search
```

```
 ◆ herdr · app                                                            17:38:06
                          ╭─ 1 ──────────────────────────╮
                          │ web                waiting ◷ │
                          │ waits for worker · 12m       │
                          │ ⎇ main                       │
                          │ 2 files +31 −4               │
                          │ ▰▰▰▰▱▱▱▱▱▱ 41%               │
                          ╰──────────────────────────────╯
                         .                ┊                .
                     .                   12m                   .
                 .                        ▼                        .
 ╭─ 2 ─────────────────────╮  ╭─ 3 ─────────────────────╮  ╭─ 4 ─────────────────────╮
 │ api           cleared ✓ │  │ worker        waiting ◷ │  │ mobile        working ⠼ │
 │ Added POST /exports     │  │ waits for mobile · 3m   │┈▶│ Reading the export scr… │
 │ ⎇ feature/exports       │  │ ⎇ fix/empty-csv         │  │ ⎇ main                  │
 │ 4 files +23 −3 committed│  │ 3 files +48 −12         │  │ no changes              │
 │ ▱▱▱▱▱▱▱▱▱▱ 4%           │  │ ▰▰▰▰▰▰▱▱▱▱ 63%          │  │ ▰▰▱▱▱▱▱▱▱▱ 22%          │
 ╰─────────────────────────╯  ╰─────────────────────────╯  ╰─────────────────────────╯
 ── messages, ✓ finished tasks ─────────────────────────────────────────────────────
 16:57:55     api  ✓ done    Added POST /exports Asked by: web, for the CSV export…
 17:25:35     web ━▶ worker  The CSV comes out empty, see the journal entry
 17:34:35  worker ━▶ mobile  Which columns does the app expect?

 web  d - git diff   m - message   c - clear context   ←→ 1-4 - another agent   q - quit
```

In this example, `api` has finished its task and its session is cleared, `web` waits for `worker`, and `worker` waits for `mobile`.

- Nodes are the team's members, with the lead on top. Another team this team has talked to is a single node with that team's name, off to the side; the other team's graph shows this team the same way. After an hour without messages, the other team's node disappears (its messages stay in the feed) and comes back with the next message.
- The frame has the color of the agent's state:

| State | Color | Meaning |
|---|---|---|
| `working` | green, shimmering | works on a task |
| `needs input` | yellow, blinking | waits for your decision, also about a serious problem |
| `waiting` | blue | ended its turn and waits for another agent: below is for whom and since when |
| `stuck` | red, blinking | waits for over a minute, and nobody it depends on is working: they wait for each other, or the answer was forgotten; the graph [reminds](#reminders) the one it depends on |
| `usage limit` | orange | Claude's usage limit has cut its turn short: below is when the limit resets, see [Usage limits](#usage-limits) |
| `cleared` | teal, ✓ | recorded its task and its session is cleared: below is the first line of the summary |
| `done` | teal, ✓ | ended its turn, you haven't looked at it yet |
| `free` | gray, ○ | waits for nobody, you can give it a task (`idle` in herdr) |
| `not running` | dashed | no such agent in herdr |

- An arrow goes from the agent that waits to the one it waits for, with the time on it. It turns from blue to red over 15 minutes, or at once if the agent is stuck. Two agents that wait for each other have an arrow at both ends.
- One agent is always picked (thick frame), at first the lead. `←→`, `Tab`, the agent's number or a click pick another. The bottom line shows what the keys do for it; they work while the graph's pane is focused, in a Russian layout too:
  - `d`, `Enter` or its number once more: its [git diff](#git-diff-of-an-agent);
  - `m`: write to it without leaving the graph. Type or paste the message in the bottom line, `Enter` sends it, `Esc` drops it, `Ctrl+W` deletes a word and `Ctrl+U` everything. The agent gets it as a message from you; a busy one reads it after its current step;
  - `c`: [clear its context](#journal-and-clean-sessions), after a warning window over the graph: `Enter` clears, any other key or a click cancels. At 75% the node starts to blink `⚠ clear context`: Claude Code compacts a 200k context at about 83%;
  - `x`: stop an agent that is working, like `Esc` in its own pane. Its context stays, so you can go on with `m`.
- A click on a line of the feed opens that line: a message, or the whole summary of a finished task. A click on another team opens the latest message with it. To select text in this pane, hold Shift (Option in some macOS terminals).
- Under the agent's task are its branch (`⎇ main`) and a bar showing how full its context is (`▰▰▰▱▱ 52%`: green, yellow, orange, red near 90%). The percentage comes from the status line that `herdr-team` sets up for each agent of the team. Until that status line is working (the agent was started before it), the graph takes the branch from git and the context size from the transcript, divided by the model's window as already reported by any status line (`~/.local/state/herdr-agent-graph/windows.json`): `≈28%`. If the window is not known yet, it shows tokens (`context ≈101k`). The agent's status line shows who it is, the same branch and context: `web, lead of app · ⎇ main · ◑ 52% · Opus`.
- Between them is how much the agent has changed: `4 files +23 −3`, new files included. While there are uncommitted changes, only they are counted; when everything is committed, it is what the branch has added to the main one, marked `committed`. `⚠ 4 files +23 −3 also web` means that `web` has changed some of the same files in another worktree of the same repository: expect a conflict. For agents that work in one folder this can't be told, git doesn't know whose change it is.
- Each message travels as a dot from sender to recipient, with the first words of its text.
- Below is the feed of messages and finished tasks: `↑↓` or the wheel to select, `Enter` to read in full, `Esc` to go back, `q` to quit. `◌ open` is unfinished work written down before a clearing or at a compaction.

The same hook writes the messages to the log, only for messages between agents of herdr-team teams. A message to another team goes into the logs of both teams. The hook logs the send attempt, so the graph counts the same text repeated within 90 seconds as one message.

### Reminders

When an agent is `stuck`, the graph writes to the one it depends on, so you don't have to. It is a plain script, no agent watches the team. The reminder names who waits and for how long, and repeats the question word for word, because the session may have been cleared since. In the feed it is a message from `graph`.

- It goes to the end of the chain: if `web` waits for `api` and `api` for `worker`, only `worker` gets it. If agents wait for each other, it goes to the one asked last.
- It is sent when that agent has been quiet for a minute, and again every 10 minutes, three times at most per question. After that the graph only keeps blinking, and it is up to you.
- An agent is not reminded if you stopped it (`x` or `Esc`) or cleared its context with work still open: it waits for you. Nor if more than an hour has passed since the question and since the agent last worked, so a team started the next day is not woken by yesterday's questions.
- Nobody is reminded while the graph is closed, and agents of another team never are: the graph can't tell what they are doing. An agent that is not running isn't either.
- The reminder waits while you are typing in the agent's pane or have a question to answer there.

To turn reminders off, set `HERDR_TEAM_REMIND=0` before starting the graph. The sent ones are in `~/.local/state/herdr-agent-graph/reminders-<team>.jsonl`.

### Usage limits

With a Claude subscription, the top line of the graph shows how much of the limits is used: `5h 62%   7d 41%`, from 90% also until when. The numbers come from the agents' status lines, so they appear after the first answer of an agent.

An agent whose turn was cut short by the limit is shown as `usage limit`. Claude Code itself waits and [goes on after the reset](https://code.claude.com/docs/en/interactive-mode#wait-for-a-usage-limit-to-reset), herdr-team does nothing for that. Until then those who wait for the agent are not `stuck`, nobody is reminded, and scheduled tasks for it wait.

Claude Code does not go on by itself if the reset is more than 24 hours away, if you have turned that off, or after three times in a row; if the computer slept for more than about half an hour, press `Enter` in the agent's pane. Five minutes after the reset the graph treats an agent that has not gone on like any other that ended its turn, so a teammate's open question is reminded of again.

### Git diff of an agent

The window opens over the graph and shows the diff in Hunk: the files on the left, the changes on the right. `Esc` or `q` closes it (a click outside does not: herdr ignores such clicks), the other keys are Hunk's own (`s` hides the files, `?` shows them all).

- It shows the folder the agent works in. There are two views, and the bottom row says which one is open: what is not committed yet, and what the branch has added to the main one up to its last commit, that is what a pull request will contain. `Ctrl+T` or a click on the bottom row switches between them. The window opens with the uncommitted changes; if there are none, with the commits of the branch, which Hunk lists at the top.
- What the agent wrote in the journal about these changes stands next to the code: the lines about files at those files, the rest at the first change.
- **Your comments.** Press `c` on a line, write, `Ctrl+S` saves the comment next to the code (`Esc` drops it; `E` edits, `D` deletes a saved one). When you close the window, the bottom row asks what to do with them: `Enter` sends them all to the agent in one message, with the file, the line and the code of each, `x` closes without sending, any other key goes back to the diff. If the agent can't take a message at that moment, for example because you have text in its input box, it gets the comments later. After you have switched the view the comments made before still show and are sent too, but can't be changed any more. This too needs a Hunk with the `--extension` option.
- Hunk gets the theme set in herdr (`[theme]` in `config.toml`), light or dark with `auto_switch`, and herdr's background. Without `[theme]` Hunk keeps its own look, the same as in a pane. Your own colors from `[theme.custom]` are not passed on.
- The window opens at the file and hunk where you closed it, separately for each folder and view. This needs a version of Hunk that has the `--extension` option; an older one starts at the top.
- The diff is a snapshot: switch the view or open the window again to see newer changes. Hunk runs without `--watch` and without its background process, so nothing stays in memory after the window is closed.

For any other pane, without a team, bind the same window to a key in `~/.config/herdr/config.toml`:

```toml
[[keys.command]]
key = "prefix+d"
type = "popup"
command = "python3 ~/herdr-team/diff-window/diff-window.py"
description = "git diff of this folder"
width = "88%"
height = "84%"
```

To use another viewer, set `HERDR_TEAM_DIFF` to a shell command before starting the graph; `$1` is what to compare with. For example, `HERDR_TEAM_DIFF='git diff "$1" | delta --paging always'`.

## Sidebar

The `agent-graph.sh` hook writes three values to the herdr pane metadata, and the `rows` lines show them under the agent:

| Row | Meaning |
|---|---|
| `⎇ main` · `◑ 52%` | the branch the team agent works in and how full its context is (from the status line, see [Team graph](#team-graph)) |
| `◐ Explore ×2, Plan` | subagents currently running under the agent |
| `→ api, worker` | whom the agent wrote to in the last hour |
| `← web` | who wrote to it |

A link counts when an agent addresses another agent or its pane: `herdr agent prompt`, `herdr pane send-text`, `send-keys`, `read`, `run`, or a [native message](#native-messages-to-try-out). The values last an hour and are cleared when the herdr server restarts. The rows are visible in the expanded sidebar.

Hook limitations:
- The arrow is set before the command runs, so a blocked send also produces it.
- A row is cut to 80 characters.
- If two hooks update the same pane at the same time, one write can be lost.

## Tests

```bash
node --test
```
