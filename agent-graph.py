#!/usr/bin/env python3
"""Live, animated graph of one Herdr agent team: who sends what to whom, inside the team and to other teams.

  agent-graph.py [--team NAME]       view. Keys for the picked agent, at first the lead: d git diff, m write to it, c clear
                                     its context, x stop it; ←→, Tab, its number or a click pick another.
                                     The bottom line shows what the keys do now
  agent-graph.py open [--team NAME]  split the calling pane to the right and start the view there
  agent-graph.py log SENDER          hook side: Claude Code PreToolUse JSON on stdin -> team message log
  agent-graph.py statusline [TEAM NAME]  Claude Code statusLine of a teammate: branch and context use -> state file,
                                     sidebar tokens $branch and $ctx, and the status line itself
  agent-graph.py typing AGENT        what would go wrong if something was typed into its pane now: "typing", the user has
                                     started a message there; "question", Claude Code asks the user something or a menu is open; else "free"
  agent-graph.py waits TEAM NAME     the agents whose answer it waits for, one per line
  agent-graph.py limited TEAM NAME   Claude Code StopFailure JSON of a teammate on stdin -> <team>/<agent>.limit.json, if it is
                                     the usage limit that has ended its turn
  agent-graph.py selftest

A team is ~/.local/state/herdr-team/<team>/ (written by herdr-team): <agent>.md per teammate, team.tsv in team order,
lead first. Only messages between agents that are in herdr-teams are logged, to
~/.local/state/herdr-agent-graph/team-<team>.jsonl, by agent-graph.sh; a message across two teams goes to both logs.
Finished tasks come from the team journal, <team>/journal.jsonl, and the start of each agent's session from
<team>/<agent>.session.json, both written by herdr-team.

While the view is open it also reminds the agent that others are stuck on, see View.remind. HERDR_TEAM_REMIND=0 turns it off.
"""
import codecs
import fcntl
import functools
import glob
import json
import math
import os
import re
import select
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import textwrap
import threading
import time
import unicodedata
from datetime import datetime

BASE = os.environ.get("XDG_STATE_HOME") or os.path.expanduser("~/.local/state")
TEAMS = os.path.join(BASE, "herdr-team")
LOGS = os.path.join(BASE, "herdr-agent-graph")
HERDR = os.environ.get("HERDR_BIN_PATH") or "herdr"

FPS, FLY, LABEL_S, FLASH_S, TYPE_S = 15, 1.5, 4.0, 0.8, 1.2
STUCK_S, LONG_S = 60, 900  # a wait turns red: after a minute if nobody is working on it, else gradually over 15 minutes
CTX_WARN = 75  # percent: the context is worth clearing before Claude Code compacts it itself, at 83% of a 200k window
REMIND_EVERY, REMIND_MAX = 600, 3  # the agent others are stuck on: how often it is reminded, how many times per question
REMIND_TTL = 3600  # an hour after the question and the agent's last work it is too late: say, the team was started again
LIMIT_TTL = 5 * 3600  # a usage limit whose end is not known: no longer than the shorter window
GUEST_TTL = 3600  # another team leaves the graph after an hour without messages; its messages stay in the feed
TOKENS = ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")
TEXT, SUB, DIM, FAINT, WHITE = (205, 214, 244), (166, 173, 200), (127, 132, 156), (69, 71, 90), (245, 245, 250)
PALETTE = [(203, 166, 247), (148, 226, 213), (137, 180, 250), (250, 179, 135),
           (245, 194, 231), (249, 226, 175), (166, 227, 161), (116, 199, 236)]
STATUS = {  # icon (None = spinner), label, colour
    "working": (None, "working", (166, 227, 161)),
    "blocked": ("⚠", "needs input", (249, 226, 175)),
    "done": ("✓", "done", (148, 226, 213)),
    "idle": ("○", "free", (127, 132, 156)),
    # Herdr knows only idle and done for an agent that ended its turn; these three are worked out here
    "waiting": ("◷", "waiting", (137, 180, 250)),
    "stuck": ("⚠", "stuck", (243, 139, 168)),
    "cleared": ("✓", "cleared", (148, 226, 213)),
    "limit": ("◷", "usage limit", (250, 179, 135)),  # Claude's usage limit has cut its turn short
    "unknown": ("?", "unknown", (127, 132, 156)),
    "offline": ("×", "not running", (88, 91, 112)),
}
SPIN = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"


# ── team and message log ──────────────────────────────────────────────────────────────────────────────

def team_of(name):
    hits = sorted(glob.glob(os.path.join(TEAMS, "*", glob.escape(name) + ".md"))) if name else []
    return os.path.basename(os.path.dirname(hits[0])) if hits else None


def members(team):
    """Teammates, lead first: the order of team.tsv, else *-lead first (teams started by an older herdr-team)."""
    try:
        with open(os.path.join(TEAMS, team, "team.tsv"), encoding="utf-8") as f:
            names = [line.split("\t")[0] for line in f if line.strip()]
        if names:
            return names
    except OSError:
        pass
    names = sorted(os.path.basename(p)[:-3] for p in glob.glob(os.path.join(TEAMS, glob.escape(team), "*.md")))
    return sorted(names, key=lambda n: not n.endswith("-lead"))


def projects(team):
    """{agent: path of its project}, from team.tsv."""
    try:
        with open(os.path.join(TEAMS, team, "team.tsv"), encoding="utf-8") as f:
            return dict(line.split("\t")[:2] for line in f if line.count("\t"))
    except OSError:
        return {}


def log_path(team):
    return os.path.join(LOGS, f"team-{team}.jsonl")


def reminders_path(team):
    return os.path.join(LOGS, f"reminders-{team}.jsonl")


def remind_due(events, name, asked, now):
    """events: the reminders sent so far. A newer question starts the count again."""
    sent = [e["ts"] for e in events if e["to"] == name and e.get("asked", 0) >= asked]
    return len(sent) < REMIND_MAX and now - max(sent, default=0) >= REMIND_EVERY


def session_state(name):
    """{"ts": start of the agent's session, "cleared": True until its first turn after /clear, "sessions": [ids]} or {}."""
    try:
        with open(os.path.join(TEAMS, team_of(name) or "", f"{name}.session.json"), encoding="utf-8") as f:
            state = json.load(f)
        return state if isinstance(state, dict) else {}
    except (OSError, ValueError):
        return {}


def limits_path():
    return os.path.join(LOGS, "limits.json")


def read_json(path):
    try:
        with open(path, encoding="utf-8") as f:
            found = json.load(f)
        return found if isinstance(found, dict) else {}
    except (OSError, ValueError):
        return {}


def write_json(path, data):
    """In one step: several agents write the same file."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.{os.getpid()}"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)
    os.replace(tmp, path)


def note_limits(found, now):
    """Keep how much of the subscription's limits is used, from the statusLine of any agent: they share one account. The one of
    an agent that has been quiet may be older than what is kept: within ten minutes the higher number of a window wins."""
    old, new = read_json(limits_path()), {}
    for key in ("five_hour", "seven_day"):
        window, kept = (found or {}).get(key) or {}, old.get(key)
        pct, resets = window.get("used_percentage"), window.get("resets_at")
        if not isinstance(pct, (int, float)) or not isinstance(resets, (int, float)):
            continue
        if kept and now - kept["ts"] < 600 and (kept["resets"] > resets + 60  # this one is about the window before
                                                or abs(kept["resets"] - resets) <= 60 and kept["pct"] >= pct):
            continue
        new[key] = {"pct": pct, "resets": resets, "ts": round(now, 3)}
    if new:
        write_json(limits_path(), {**old, **new})


def limits_now(now):
    """{"five_hour" | "seven_day": {"pct", "resets", "ts"}}: the windows that are not over yet."""
    return {k: w for k, w in read_json(limits_path()).items() if w["resets"] > now}


def limit_hook(team, name, hook, now):
    """StopFailure: the usage limit has ended the agent's turn. Its next prompt removes the note: Claude Code's own one, when it
    goes on by itself after the reset, or anybody else's. The end is that of the window that is used up."""
    if name not in members(team) or not isinstance(hook, dict) or hook.get("error") != "rate_limit":
        return
    over = [w["resets"] for w in limits_now(now).values() if w["pct"] >= 95]
    said = re.search(r"\bresets? [^\n·(]+", str(hook.get("last_assistant_message") or ""))
    if not over and not said:
        return  # too many requests at the moment, not the subscription's limit
    write_json(os.path.join(TEAMS, team, f"{name}.limit.json"),
               {"ts": round(now, 3), "until": max(over, default=round(now) + LIMIT_TTL), "text": said[0].strip()[:60] if said else ""})


def limit_of(team, name, now):
    """The note of limit_hook while it holds, else {}. Some minutes after the reset Claude Code should have gone on; if it has
    not (the computer slept, or it was told not to), the agent is one that has ended its turn, like any other."""
    note = read_json(os.path.join(TEAMS, team or "", f"{name}.limit.json"))
    return note if note and now < note["until"] + 300 else {}


OPS = {";", "&", "&&", "|", "||", "(", ")", ";;", "|&"}
VALUED = {"--timeout", "--until"}
PREFIX = re.compile(r"^\s*\[from [^\]]*\]\s*")
ASK = re.compile(r"^\s*\[from [^\]]*\breply needed\]")
HEREDOC = re.compile(r"(?<!<)<<-?[ \t]*['\"\\]?(\w+)['\"]?([^\n]*)\n(.*?)^\t*\1[ \t]*$", re.S | re.M)
TAKEN = re.compile(r"<<\0(\d+)\0[^\n]*")
CAT = re.compile(r"\$\(\s*cat\s*<<\0(\d+)\0\s*\)")


def prompts(command):
    """(target, text, needs a reply) of every `herdr agent prompt TARGET TEXT` in a shell command. Agents write long texts
    as "$(cat <<'EOF' ...)": the heredocs are taken out first, the quotes in them are text and not shell."""
    docs = []

    def take(m):
        docs.append(m)
        return f"<<\0{len(docs) - 1}\0{m[2]}"
    try:
        lex = shlex.shlex(HEREDOC.sub(take, command), posix=True, punctuation_chars=";&|()")
        lex.whitespace_split = True
        toks = list(lex)
    except ValueError:
        return []
    found = []
    for i, tok in enumerate(toks):
        if os.path.basename(tok) != "herdr" or toks[i + 1:i + 3] != ["agent", "prompt"]:
            continue
        pos, j = [], i + 3
        while j < len(toks) and len(pos) < 2 and toks[j] not in OPS:
            if toks[j].startswith("--"):
                j += 2 if toks[j] in VALUED else 1
                continue
            pos.append(toks[j])
            j += 1
        if len(pos) == 2:
            text = CAT.sub(lambda m: docs[int(m[1])][3].rstrip("\n"), pos[1])
            text = TAKEN.sub(lambda m: docs[int(m[1])][0], text)  # the message only quotes a heredoc: as it was
            found.append((pos[0], PREFIX.sub("", text).strip(), bool(ASK.match(text))))
    return found


def log_hook(sender, hook):
    """Append the messages of one PreToolUse call (Bash, or SendMessage with the recipient's name in "to") between agents of
    herdr-teams, to the log of each team involved. Logs the attempt: delivery is not known yet."""
    mine = team_of(sender)
    if not mine or not isinstance(hook, dict):
        return
    given = hook.get("tool_input") or {}
    if hook.get("tool_name") == "SendMessage":
        text = str(given.get("message") or "")  # none: it only wants to know when the other one is idle
        found = [(given.get("to"), PREFIX.sub("", text).strip(), bool(ASK.match(text)))] if text.strip() else []
    else:
        found = prompts(given.get("command") or "")
    by_team = {}
    for to, text, ask in found:
        theirs = team_of(to)
        if to == sender or not theirs:
            continue
        line = json.dumps({"ts": round(time.time(), 3), "from": sender, "to": to, "from_team": mine,
                           "to_team": theirs, "text": text[:4000], **({"ask": True} if ask else {})}, ensure_ascii=False)
        for team in dict.fromkeys((mine, theirs)):
            by_team.setdefault(team, []).append(line)
    for team, lines in by_team.items():
        os.makedirs(LOGS, exist_ok=True)
        with open(log_path(team), "a", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")


# ── branch and context of each teammate ──────────────────────────────────────────────────────────────

def status_path(pane):
    return os.path.join(LOGS, f"status-{pane}.json")


WINDOWS = os.path.join(LOGS, "windows.json")  # context window size per model, as the statusLine reported it


def windows():
    try:
        with open(WINDOWS, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def window_of(model):
    """Context window of a model id from the transcript ("claude-opus-5-5"), learned from any statusLine."""
    known = windows()
    return known.get(model) or next((size for m, size in known.items() if m.split("[")[0] == model), None)


def git(cwd, *args):
    """Output of a git command, "" if it failed."""
    try:
        done = subprocess.run(["git", "-C", cwd, *args], capture_output=True, encoding="utf-8", errors="surrogateescape", timeout=5)
    except (OSError, subprocess.SubprocessError):
        return ""
    return done.stdout.strip() if done.returncode == 0 else ""


def git_branch(cwd):
    """Current branch of the repository at cwd, "@sha" when detached, None outside git."""
    if not cwd:
        return None
    branch = git(cwd, "rev-parse", "--abbrev-ref", "HEAD")
    if branch == "HEAD":
        return "@" + git(cwd, "rev-parse", "--short", "HEAD")
    return branch or None


@functools.lru_cache(4096)
def count_lines(path, mtime, size):
    """Lines of a new file; the time and the size are here for the cache."""
    try:
        with open(path, "rb") as f:
            data = f.read(1 << 20)
    except OSError:
        return 0
    return 0 if b"\0" in data[:8000] else data.count(b"\n") + (data[-1:] not in (b"", b"\n"))


def changes(cwd):
    """What the diff window will show for this folder, in numbers: {"files", "added", "deleted", "committed": all of it is
    in the commits of the branch, "top", "repo", "touched": paths changed since the main branch}, None outside git."""
    where = git(cwd, "rev-parse", "--show-toplevel", "--git-common-dir", "HEAD").split("\n") if cwd else []
    if len(where) != 3:
        return None
    top, repo, head = where[0], os.path.realpath(os.path.join(cwd, where[1])), where[2]

    def count(*args):  # diff-index and diff-tree: unlike git diff, they never lock the index, the agent may be committing
        rows = re.findall(r"(?:^|\0)(\d+|-)\t(\d+|-)\t", git(top, *args, "--numstat", "-z", "-M", "--no-ext-diff") + "\0")
        return [len(rows)] + [sum(int(r[k]) for r in rows if r[k] != "-") for k in (0, 1)]
    new = [p for p in git(top, "ls-files", "-o", "--exclude-standard", "-z").split("\0") if p]
    total, committed = count("diff-index", head), False
    for path in new:
        full = os.path.join(top, path)
        try:
            st = os.lstat(full)
        except OSError:
            continue
        total[0] += 1
        total[1] += count_lines(full, st.st_mtime_ns, st.st_size) if stat.S_ISREG(st.st_mode) else 0
    fork = next(filter(None, (git(top, "merge-base", head, main) for main in
                              ("origin/HEAD", "origin/main", "origin/master", "main", "master"))), "")
    if not total[0] and fork and fork != head:
        total, committed = count("diff-tree", "-r", fork, head), True
    touched = {p for p in git(top, "diff-index", "--name-only", "-z", fork or head).split("\0") if p} | set(new)
    return {"files": total[0], "added": total[1], "deleted": total[2], "committed": committed,
            "top": top, "repo": repo, "touched": touched}


def overlaps(changed):
    """{agent: agents that have changed the same files}: in other worktrees of the same repository. Agents in one folder
    are left out: git can't tell whose change it is."""
    found = {}
    for a, x in changed.items():
        for b, y in changed.items():
            if a != b and x["repo"] == y["repo"] and x["top"] != y["top"] and x["touched"] & y["touched"]:
                found.setdefault(a, []).append(b)
    return found


def open_changes(folders, about):
    """Open the window with the git diff of the first of these folders that is a repository: diff-window/, a Herdr
    popup. about: variables for it. Returns what went wrong, None if it is open."""
    folder = next((f for f in folders if git_branch(f)), folders[-1] if folders else None)
    if not folder:
        return "the folder of this agent is not known"
    # Herdr's own PATH may lack hunk
    env = [f"{k}={os.environ[k]}" for k in ("PATH", "HERDR_TEAM_DIFF") if os.environ.get(k)] + [f"{k}={v}" for k, v in about.items()]
    try:
        done = subprocess.run([HERDR, "plugin", "pane", "open", "--plugin", "herdr-team", "--entrypoint", "changes",
                               "--cwd", folder, *(x for e in env for x in ("--env", e))], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError) as e:
        return str(e)
    said = done.stdout + done.stderr
    if "plugin_not_found" in said or "plugin_manifest_unavailable" in said:
        return "the diff window is not installed: run ./install.sh of herdr-team"
    if "ui_busy" in said:
        return "Herdr shows another window: close it first"
    return None if done.returncode == 0 and '"error"' not in said else clean(said) or "Herdr could not open the diff window"


def said(done):
    """What a command has printed, on one line; for an error of Herdr, its message."""
    out = (done.stderr + done.stdout).strip()
    try:
        return clean(json.loads(out)["error"]["message"])
    except (ValueError, KeyError, TypeError):
        return clean(out)


SGR = re.compile(r"\x1b\[([0-9;]*)m")


def input_box(plain):
    """Where Claude Code's input box starts on the screen: the last line right under a rule that starts with ❯, or with ! in
    shell mode; in a very low pane the rule above it is cut off. None if something else is shown there."""
    rule = lambda i: plain[i].strip().startswith("─")
    return next((i for i in range(len(plain) - 1, -1, -1)
                 if plain[i][:1] in ("❯", "!") and (rule(i - 1) if i else rule(1) if plain[1:] else False)), None)


def typed(screen):
    """What the user has typed in Claude Code's input box, from the pane with its colours (herdr agent read --format ansi).
    Dim or grey text in it is a hint, not the user's, and so is the letter right before it that the cursor stands on (inverse).
    In shell mode the ! counts too: whatever is added runs as a command."""
    lines = [line.rstrip("\r") for line in screen.split("\n")]
    plain = [SGR.sub("", line) for line in lines]
    rule = lambda i: plain[i].strip().startswith("─")
    box = input_box(plain)
    if box is None:
        return ""
    text, dim, grey, cursor = [], False, False, False
    for i in range(box, len(lines)):
        if i > box and rule(i):
            break
        for n, part in enumerate(SGR.split(lines[i])):  # text, codes, text, codes, …
            if n % 2:
                dim, grey = shade(part, dim, grey)
                cursor = part.split(";")[-1] == "7" or cursor and part not in ("", "0", "27")
            elif part and (dim or grey):
                if text and text[-1][1]:
                    text.pop()
            elif part:
                text.append((part, cursor))
        text.append(("\n", False))
    text = [part for part, _ in text]
    return "".join(text).replace("❯", "", 1).strip()


def shade(codes, dim, grey):
    """dim, grey: how the text goes on after these SGR codes."""
    c, i = codes.split(";"), 0
    while i < len(c):
        x = c[i]
        if x in ("", "0"):
            dim = grey = False
        elif x in ("2", "22"):
            dim = x == "2"
        elif x in ("38", "48", "58"):  # a colour by number or by RGB: its own numbers are not codes
            rgb = c[i + 2:i + 5] if c[i + 1:i + 2] == ["2"] else []
            if x == "38":
                grey = len(rgb) == 3 and rgb[0] == rgb[1] == rgb[2] and rgb[0].isdigit() and 40 <= int(rgb[0]) < 200
            i += 4 if c[i + 1:i + 2] == ["2"] else 2
        elif x.isdigit() and (30 <= int(x) <= 39 or 90 <= int(x) <= 97):
            grey = x == "90"
        i += 1
    return dim, grey


HINT = re.compile(r"(?:^|·)[\s│]*(?:esc to cancel|tab to amend|enter to (?:select|confirm)\b[^·]*)\s*(?:·|$)", re.I)


def asking(screen):
    """Does Claude Code show something else instead of its input box: a question, a permission, a plan, a menu such as
    /config? A message would go there, and the Enter after it would answer or change something. Herdr knows most questions
    ("blocked"), but not all, and calls an agent with an open menu idle."""
    lines = [SGR.sub("", line).rstrip() for line in screen.split("\n")]
    box = input_box(lines)
    if box is None:
        return any(lines)  # nothing at all: the screen could not be read
    # it is the input box, unless it is the last choice of a question, which has a rule above it too
    end = next((i for i in range(box + 1, len(lines)) if lines[i].strip().startswith("─")), len(lines))
    return any(HINT.search(line) for line in lines[box + 1:end]) or any(line.strip().startswith("search prompts:") for line in lines[end:])


def taken(agent):
    """Why nothing may be typed into the agent's pane now: "typing", the user has started a message in its input box and it
    would be added to that; "question", it would go to a question or a menu that is open instead. None if it may."""
    def read(*source):
        try:
            done = subprocess.run([HERDR, "agent", "read", agent, *source], capture_output=True, text=True,
                                  stdin=subprocess.DEVNULL, timeout=20)
        except (OSError, subprocess.SubprocessError):
            return ""
        return done.stdout if done.returncode == 0 else ""
    # not "visible": the user may have scrolled up. "detection" is the screen without that, but it has no colours
    if asking(read("--source", "detection")):
        return "question"
    return "typing" if typed(read("--source", "recent", "--lines", "100", "--format", "ansi")) else None


def tell(*command):
    """herdr agent prompt | send-keys …: returns what went wrong, None if it is done."""
    why = taken(command[1]) if command[0] == "prompt" else None
    if why:
        return ("it is waiting for your decision, answer it first" if why == "question" else
                "you have started a message in its pane: send it or clear it there first")
    try:
        done = subprocess.run([HERDR, "agent", *command], capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.SubprocessError) as e:
        return str(e)
    if "agent_blocked" in done.stdout + done.stderr:
        return "it is waiting for your decision, answer it first"
    return None if done.returncode == 0 else said(done) or "Herdr could not do it"


def team_script(team, name):
    """Where herdr-team is: the agent's own hooks call it. None if the team was started by an older version."""
    try:
        with open(os.path.join(TEAMS, team, f"{name}.settings.json"), encoding="utf-8") as f:
            return shlex.split(json.load(f)["hooks"]["Stop"][0]["hooks"][0]["command"])[0]
    except (OSError, ValueError, KeyError, IndexError, TypeError):
        return None


def ask_to_clear(team, name):
    """herdr-team --clear: the agent writes down what is open, then its session is cleared. Returns what went wrong."""
    script = team_script(team, name)
    if not script:
        return "run herdr-team again: this team was started by an older version"
    try:
        done = subprocess.run([script, "--clear", team, name], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError) as e:
        return str(e)
    return None if done.returncode == 0 else said(done) or "herdr-team could not do it"


def ctx_icon(pct):
    return "○◔◑◕●"[sum(pct >= p for p in (20, 45, 70, 90))]


def statusline(data, team="", name=""):
    """Run by Claude Code as the statusLine command of a teammate (JSON on stdin), prints the status line."""
    cw = data.get("context_window") or {}
    size, pct = cw.get("context_window_size") or 0, cw.get("used_percentage")
    if pct is None and size:
        used = sum((cw.get("current_usage") or {}).get(k) or 0 for k in TOKENS)
        pct = 100 * used / size if used else None
    cwd = (data.get("workspace") or {}).get("current_dir") or data.get("cwd") or ""
    status = {"branch": git_branch(cwd), "ctx": None if pct is None else round(pct), "size": size, "cwd": cwd}
    ctx = "" if status["ctx"] is None else f"{ctx_icon(status['ctx'])} {status['ctx']}%"
    pane = os.environ.get("HERDR_PANE_ID")
    if pane:
        try:
            with open(status_path(pane), encoding="utf-8") as f:
                old = json.load(f)
        except (OSError, ValueError):
            old = {}
        if {k: old.get(k) for k in status} != status:  # the sidebar hears only of changes: a herdr call is slow
            os.makedirs(LOGS, exist_ok=True)
            with open(status_path(pane), "w", encoding="utf-8") as f:
                json.dump({**status, "ts": round(time.time(), 3)}, f, ensure_ascii=False)
            try:
                subprocess.run([HERDR, "pane", "report-metadata", pane, "--source", "agent-status",
                                "--token", "branch=" + (f"⎇ {status['branch']}" if status["branch"] else ""),
                                "--token", f"ctx={ctx}"], capture_output=True, timeout=3)
            except (OSError, subprocess.SubprocessError):
                pass
    note_limits(data.get("rate_limits"), time.time())
    model_id = (data.get("model") or {}).get("id") or ""
    if model_id and size and windows().get(model_id) != size:
        os.makedirs(LOGS, exist_ok=True)
        with open(WINDOWS, "w", encoding="utf-8") as f:
            json.dump({**windows(), model_id: size}, f)
    model = (data.get("model") or {}).get("display_name") or ""
    who = f"{name}, {'lead of' if members(team)[:1] == [name] else 'team'} {team}" if name else ""
    print(" · ".join(x for x in (who, f"⎇ {status['branch']}" if status["branch"] else "", ctx, model) if x))


def transcript_tail(session_id):
    """The last lines of a Claude Code transcript, the latest first."""
    hits = glob.glob(os.path.join(os.path.expanduser("~/.claude/projects"), "*", glob.escape(session_id) + ".jsonl"))
    if not session_id or not hits:
        return []
    try:
        with open(hits[0], "rb") as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - 262144))
            return f.read().split(b"\n")[::-1]
    except OSError:
        return []


def interrupted(session_id):
    """Did the user stop the last turn of this session (Esc, or x in the graph)?"""
    for line in transcript_tail(session_id):
        try:
            e = json.loads(line)
            if e.get("type") not in ("user", "assistant") or e.get("isSidechain") or e.get("isMeta"):
                continue
            content = e["message"]["content"]
            texts = [content] if isinstance(content, str) else [c.get("text") or "" for c in content]
        except (ValueError, AttributeError, KeyError, TypeError):
            continue
        return any(t.startswith("[Request interrupted by user") for t in texts)
    return False


def transcript_tokens(session_id):
    """(context size, model) of the latest request in a Claude Code transcript; the fallback until the statusLine runs."""
    for line in transcript_tail(session_id):
        if b'"usage"' not in line:
            continue
        try:
            message = json.loads(line).get("message") or {}
        except (ValueError, AttributeError):
            continue
        used = sum((message.get("usage") or {}).get(k) or 0 for k in TOKENS)
        if used and message.get("model") != "<synthetic>":
            return used, message.get("model") or ""
    return None


def short(n):
    return f"{n / 1e6:.1f}M" if n >= 999500 else f"{n / 1e3:.0f}k" if n >= 1000 else str(n)


def ago(seconds):
    m = int(max(0, seconds) // 60)
    return "just now" if m < 1 else f"{m}m" if m < 60 else f"{m // 60}h {m % 60}m" if m < 1440 else f"{m // 1440}d"


class Feed:
    """Tail of the team log, or of the team journal, read by byte offset."""

    def __init__(self, path):
        self.path, self.pos, self.buf, self.events = path, 0, b"", []

    def poll(self):
        try:
            if os.path.getsize(self.path) < self.pos:
                self.pos, self.buf = 0, b""
            with open(self.path, "rb") as f:
                f.seek(self.pos)
                chunk = f.read()
                self.pos = f.tell()
        except OSError:
            return []
        *lines, self.buf = (self.buf + chunk).split(b"\n")
        new = []
        for line in lines:
            try:
                e = json.loads(line.decode("utf-8", "replace"))
            except ValueError:
                continue
            if isinstance(e, dict) and "agent" in e:  # a finished task from the journal
                e = {**e, "from": e["agent"], "to": "journal", "done": True}
            if not isinstance(e, dict) or not {"ts", "from", "to", "text"} <= e.keys():
                continue
            # the same prompt sent again after agent_blocked is one message
            if any((p["from"], p["to"], p["text"]) == (e["from"], e["to"], e["text"]) and e["ts"] - p["ts"] < 90
                   for p in self.events[-20:]):
                continue
            self.events.append(e)
            new.append(e)
        del self.events[:-500]
        return new


def unanswered(messages, tasks, session):
    """{agent: [(whom, since), ...]}: who has asked whom ("[from X, reply needed]") and got no answer yet. A question
    in return is not an answer. Finishing the task or starting a new session ends the wait of the agent itself, but
    not when the user has cleared it with the work still open. session(name): its session_state."""
    asked, finished, found = {}, {}, {}
    for e in messages:
        if e.get("ask"):
            asked[(e["from"], e["to"])] = e["ts"]
        else:
            asked.pop((e["to"], e["from"]), None)
    for e in tasks:
        if not e.get("open"):
            finished[e["from"]] = e["ts"]
    for (a, b), ts in asked.items():
        if ts > max(session(a).get("ts") or 0, finished.get(a, 0)):
            found.setdefault(a, []).append((b, ts))
    return {a: sorted(w, key=lambda x: x[1]) for a, w in found.items()}


def waits_for(team, name):
    """Whom the agent has asked and got no answer from: herdr-team wants to know when it stops in the middle of a job step."""
    messages, tasks = Feed(log_path(team)), Feed(os.path.join(TEAMS, team, "journal.jsonl"))
    messages.poll()
    tasks.poll()
    return [whom for whom, _ in unanswered(messages.events, tasks.events, session_state).get(name, [])]


class Problems:
    """The serious problems of the team, <team>/problems/<n>.json, written by herdr-team --serious and --solved."""

    def __init__(self, team):
        self.pattern, self.mtimes, self.read_at, self.events = os.path.join(TEAMS, glob.escape(team), "problems", "*.json"), {}, 0, []

    def poll(self, now):
        """Read again what has changed, at most once a second. Returns the changed ones."""
        if 0 <= now - self.read_at < 1:
            return []
        self.read_at, new = now, []
        for path in glob.glob(self.pattern):
            try:
                mtime = os.stat(path).st_mtime_ns
                if self.mtimes.get(path) == mtime:
                    continue
                with open(path, encoding="utf-8") as f:
                    p = json.load(f)
                e = {"ts": p["ts"], "from": p["agent"], "to": "you", "text": p["text"], "problem": p["id"], "solved": p.get("solved")}
            except (OSError, ValueError, KeyError, TypeError):  # being written right now
                continue
            self.mtimes[path] = mtime
            new.append(e)
        changed = {e["problem"] for e in new}
        self.events = sorted([e for e in self.events if e["problem"] not in changed] + new, key=lambda e: e["ts"])
        return new

    def open(self):
        return [e for e in self.events if not e["solved"]]


class Agents(threading.Thread):
    """Live agent states, polled off the frame loop (one herdr call takes a few hundred ms)."""

    def __init__(self):
        super().__init__(daemon=True)
        self.by_name, self.status, self.slow, self.sessions = {}, {}, {}, {}
        self.changes, self.overlaps, self.limits, self.usage = {}, {}, {}, {}

    def run(self):
        tick = 0
        while True:
            try:
                out = subprocess.run([HERDR, "agent", "list"], capture_output=True, text=True, timeout=5).stdout
                self.by_name = {a["name"]: a for a in json.loads(out)["result"]["agents"] if a.get("name")}
            except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
                pass
            self.status = {n: self.read_status(n, a, tick % 4 == 0) for n, a in self.by_name.items()}
            self.sessions = {n: session_state(n) for n in self.by_name}
            self.limits = {n: limit_of(team_of(n), n, time.time()) for n in self.by_name}
            self.usage = limits_now(time.time())
            if tick % 4 == 0:
                found = {n: changes((self.status.get(n) or {}).get("cwd") or a.get("foreground_cwd") or a.get("cwd"))
                         for n, a in self.by_name.items() if team_of(n)}
                self.changes = {n: c for n, c in found.items() if c}
                self.overlaps = overlaps(self.changes)
            tick += 1
            time.sleep(1.5)

    def read_status(self, name, agent, refresh):
        """{"branch", "ctx" (percent), "tokens"}: from the teammate's statusLine, else from git and its transcript."""
        try:
            with open(status_path(agent.get("pane_id", "")), encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError):
            pass
        if refresh or name not in self.slow:  # ponytail: git and the transcript every ~6 s, enough for a glance
            session = (agent.get("agent_session") or {}).get("value") or ""
            used, model = transcript_tokens(session) or (None, "")
            size = window_of(model) if used else None
            self.slow[name] = {"branch": git_branch(agent.get("foreground_cwd") or agent.get("cwd")),
                               "ctx": round(100 * used / size) if size else None, "estimate": True, "tokens": used}
        return self.slow[name]


# ── drawing ───────────────────────────────────────────────────────────────────────────────────────────

def mix(a, b, k):
    k = max(0.0, min(1.0, k))
    return tuple(round(x + (y - x) * k) for x, y in zip(a, b))


def ease(t):
    t = max(0.0, min(1.0, t))
    return t * t * (3 - 2 * t)


def lerp(p, q, u):
    return p[0] + (q[0] - p[0]) * u, p[1] + (q[1] - p[1]) * u


def clean(text, keep_spaces=False):
    """Single-width printable characters only, so the columns line up."""
    text = str(text) if keep_spaces else " ".join(str(text).split())
    return "".join(c for c in text if unicodedata.east_asian_width(c) not in "WF" and unicodedata.category(c)[0] != "C")


def cut(text, width):
    if width <= 0:
        return ""
    return text if len(text) <= width else text[:width - 1] + "…"


class Canvas:
    BITS = ((0x01, 0x08), (0x02, 0x10), (0x04, 0x20), (0x40, 0x80))  # braille dot per 2x4 sub-pixel

    def __init__(self, w, h):
        self.w, self.h = w, h
        self.cells = [[(" ", None, False)] * w for _ in range(h)]
        self.dots = {}

    def put(self, x, y, text, fg=None, bold=False):
        if 0 <= y < self.h:
            row = self.cells[y]
            for k, c in enumerate(text):
                if 0 <= x + k < self.w:
                    row[x + k] = (c, fg, bold)

    def dot(self, px, py, fg):
        px, py = int(px), int(py)
        cx, cy = px // 2, py // 4
        if 0 <= cx < self.w and 0 <= cy < self.h:
            bits = self.dots.get((cx, cy), (0, fg))[0]
            self.dots[(cx, cy)] = (bits | self.BITS[py % 4][px % 2], fg)

    def flush_dots(self):
        for (cx, cy), (bits, fg) in self.dots.items():
            self.put(cx, cy, chr(0x2800 + bits), fg)
        self.dots = {}

    def box(self, x, y, bw, bh, border, dashed=False, heavy=False):
        h, v, a, b, c, d = "━┃┏┓┗┛" if heavy else "┄┆╭╮╰╯" if dashed else "─│╭╮╰╯"
        self.put(x, y, a + h * (bw - 2) + b, border)
        for r in range(1, bh - 1):
            self.put(x, y + r, v + " " * (bw - 2) + v, border)
        self.put(x, y + bh - 1, c + h * (bw - 2) + d, border)

    def frame(self):
        out, last = [], None
        for y, row in enumerate(self.cells):
            out.append(f"\x1b[{y + 1};1H")
            for c, fg, bold in (row if y < self.h - 1 else row[:-1]):  # never the last cell: it scrolls
                if (fg, bold) != last:
                    last = (fg, bold)
                    out.append("\x1b[0" + (";1" if bold else "") + (";38;2;%d;%d;%d" % fg if fg else "") + "m")
                out.append(c)
        return "".join(out) + "\x1b[0m"


def inside(p, box):
    x, y, bw, bh = box
    return x * 2 <= p[0] < (x + bw) * 2 and y * 4 <= p[1] < (y + bh) * 4


def span(p0, p1, ba, bb):
    """Part of the p0 -> p1 segment outside both boxes, as (u0, u1)."""
    n = 120
    u0 = next((i / n for i in range(n + 1) if not inside(lerp(p0, p1, i / n), ba)), 0.0)
    u1 = next((i / n for i in range(n, -1, -1) if not inside(lerp(p0, p1, i / n), bb)), 1.0)
    return u0, max(u0, u1)


class View:
    def __init__(self, team, poll_agents=True):
        self.team, self.names = team, members(team)
        self.color = {n: PALETTE[i % len(PALETTE)] for i, n in enumerate(self.names)}
        self.node = {n: n for n in self.names}  # agent -> its node; agents of another team share the node "@team"
        self.guests = {}  # "@team" -> its agents that talked to this team, in order of appearance
        self.last = {}  # "@team" -> time of its latest message with this team
        self.problems = Problems(team)
        self.problems.poll(time.time())
        self.feed = Feed(log_path(team))
        self.journal = Feed(os.path.join(TEAMS, team, "journal.jsonl"))
        self.journal.poll()
        self.reminders = Feed(reminders_path(team))
        self.reminders.poll()
        self.reminding = poll_agents and os.environ.get("HERDR_TEAM_REMIND") != "0"
        self.quiet, self.worked = {}, {}  # agent -> since when it has been seen quiet, when it was last seen at work
        self.checked, self.sending = 0, None
        for e in self.feed.poll():  # history: shown in the feed, no packets
            self.place(e)
        self.items = self.everything()  # the feed on screen: messages and finished tasks by time
        self.agents = Agents()
        if poll_agents:
            self.agents.start()
        self.packets, self.sel, self.top, self.modal, self.mscroll = [], None, 0, False, 0
        self.boxes, self.rows = {}, []  # what is where on the screen, for clicks: node -> box, (first line, last line, item)
        self.projects, self.busy, self.notice = projects(team), None, ("", 0)  # the notice: text, shown until
        self.picked = self.names[0]  # the agent the keys d, m, c and x are for: there is always one
        self.draft = None  # the message being typed to it
        self.confirm = False  # c was pressed: clear its context?

    # input
    def key(self, k):
        ev = self.items
        if self.draft is not None:
            self.type(k)
            return True
        asked, self.confirm = self.confirm, False
        if asked:  # any other key or a click only closes the question
            if k in ("\r", "\n"):
                self.clear(self.picked)
            return True
        if isinstance(k, tuple):
            self.click(*k)
            return True
        k = {"в": "d", "й": "q", "ь": "m", "с": "c", "ч": "x"}.get(k, k)  # the same keys in the Russian layout
        if self.modal:
            if k in ("\x1b", "\r", "\n", "q"):
                self.modal = False
            elif k == "UP":
                self.mscroll = max(0, self.mscroll - 1)
            elif k == "DOWN":
                self.mscroll += 1
            return True
        if k == "q":
            return False
        if k in "123456789" and int(k) <= len(self.names):
            name = self.names[int(k) - 1]
            if name == self.picked and self.sel is None:
                self.show_changes(name)
            self.picked, self.sel = name, None
        elif k in ("RIGHT", "\t", "LEFT", "BACKTAB"):
            at = self.names.index(self.picked) + (-1 if k in ("LEFT", "BACKTAB") else 1)
            self.picked, self.sel = self.names[at % len(self.names)], None
        elif k == "d" or k in ("\r", "\n") and self.sel is None:
            self.show_changes(self.picked)
        elif k in ("m", "c", "x") and self.agents.by_name and self.picked not in self.agents.by_name:
            self.notice = (f"{self.picked} is not running", time.time() + 8)
        elif k == "m":
            self.draft, self.sel = "", None
        elif k == "x" and self.status(self.picked) != "working":
            self.notice = (f"{self.picked} is not working now", time.time() + 8)
        elif k == "x":
            self.stop(self.picked)
        elif k == "c" and self.cleared(self.picked):
            self.notice = (f"{self.picked}: its context is clean already", time.time() + 8)
        elif k == "c":
            self.confirm, self.sel = True, None
        elif k == "UP" and ev:
            self.sel = len(ev) - 1 if self.sel is None else max(0, self.sel - 1)
        elif k == "DOWN" and self.sel is not None:
            self.sel = None if self.sel >= len(ev) - 1 else self.sel + 1
        elif k in ("\r", "\n") and ev:
            self.modal, self.mscroll = True, 0
        elif k == "\x1b":
            self.sel = None
        return True

    def type(self, k):
        """A key while a message is being typed: Enter sends it, Esc drops it."""
        if k in ("\r", "\n"):
            text, self.draft = self.draft.strip(), None
            if text:
                self.message(self.picked, text)
        elif k == "\x1b":
            self.draft = None
        elif k in ("\x7f", "\b"):
            self.draft = self.draft[:-1]
        elif k == "\x17":  # Ctrl+W, Option+Backspace
            self.draft = re.sub(r"\S*\s*$", "", self.draft)
        elif k == "\x15":  # Ctrl+U
            self.draft = ""
        elif isinstance(k, str) and k.startswith(PASTE):
            self.draft += k[len(PASTE):].replace("\r\n", "\n").replace("\r", "\n")
        elif isinstance(k, str) and len(k) == 1 and k.isprintable():
            self.draft += k

    def later(self, notice, work):
        """Off the frame loop: a herdr call takes a few hundred ms. work returns what to say when it is done."""
        def run():
            self.notice = (work() or "", time.time() + 8)
        self.notice = (notice, time.time() + 8)
        self.busy = threading.Thread(target=run, daemon=True)
        self.busy.start()

    def message(self, name, text):
        def work():
            # the space: a message may start with a dash, and it is not an option of herdr
            problem = tell("prompt", name, " " * text.startswith("-") + text)
            if problem and self.draft is None and self.picked == name:  # do not lose what was typed
                self.draft = text
            return f"{name}: {problem}" if problem else f"sent to {name}"
        self.later(f"sending to {name}…", work)

    def clear(self, name):
        def work():
            problem = ask_to_clear(self.team, name)
            return f"{name}: {problem}" if problem else f"{name} writes down what is open, then its context is cleared"
        self.later(f"asking {name} to write down what is open…", work)

    def stop(self, name):
        """Interrupt its turn, as Esc does in its own pane: the context stays."""
        def work():
            problem = tell("send-keys", name, "esc")
            return f"{name}: {problem}" if problem else f"{name} is stopped, m - tell it what to do"
        self.later(f"stopping {name}…", work)

    def cleared(self, name):
        """Cleared, and nothing has been asked of it since."""
        return bool((self.agents.sessions.get(name) or {}).get("cleared")) and (
            self.status(name) in ("idle", "done"))

    def status(self, name):
        return (self.agents.by_name.get(name) or {}).get("agent_status")

    def click(self, x, y):
        """On an agent: picks it. On the serious problem at the top: opens it. On another team: its latest message. On a line of the feed: that line."""
        if self.modal:
            self.modal = False
            return
        node = next((n for n, (bx, by, bw, bh) in self.boxes.items() if bx <= x < bx + bw and by <= y < by + bh), None)
        if node in self.names:
            self.picked, self.sel = node, None
            return
        if y == 1 and time.time() >= self.notice[1] and self.problems.open():
            hit = self.items.index(self.problems.open()[0])
        elif node:
            hit = next((i for i in range(len(self.items) - 1, -1, -1)
                        if node in (self.node.get(self.items[i]["from"]), self.node.get(self.items[i]["to"]))), None)
        else:
            hit = next((i for first, last, i in self.rows if first <= y <= last), None)
        if hit is not None:
            self.sel, self.modal, self.mscroll = hit, True, 0

    def show_changes(self, name):
        if self.busy and self.busy.is_alive():
            return
        self.picked, self.sel = name, None
        a = self.agents.by_name.get(name) or {}
        # where the agent works now, which may be a worktree, else its project
        folders = [(self.agents.status.get(name) or {}).get("cwd"), a.get("foreground_cwd"), a.get("cwd"), self.projects.get(name)]
        folders = [f for f in folders if f]

        def work():
            about = {"HERDR_TEAM_AGENT": name, "HERDR_TEAM_JOURNAL": os.path.join(TEAMS, self.team, "journal.jsonl")}
            script = team_script(self.team, name)
            if script:  # the user's comments in the window go to the agent through it
                about.update(HERDR_TEAM=self.team, HERDR_TEAM_SCRIPT=script)
            problem = open_changes(folders, about)
            return problem and f"{name}: {problem}"
        self.later(f"opening the changes of {name}…", work)

    # state
    def everything(self):
        return sorted(self.merged() + self.problems.events, key=lambda e: e["ts"])

    def place(self, e):
        """Give an agent of another team a node: one per team; remember when that team last talked."""
        for side in ("from", "to"):
            name = e[side]
            if name in self.node:
                if self.node[name] in self.guests:
                    self.last[self.node[name]] = max(self.last[self.node[name]], e["ts"])
                continue
            key = "@" + (e.get(side + "_team") or team_of(name) or "?")
            if key not in self.guests:
                self.guests[key] = []
                self.color[key] = PALETTE[(len(self.names) + len(self.guests) - 1) % len(PALETTE)]
            self.guests[key].append(name)
            self.node[name], self.color[name] = key, self.color[key]
            self.last[key] = max(self.last.get(key, 0), e["ts"])

    def merged(self):
        return sorted(self.feed.events + self.journal.events + self.reminders.events, key=lambda e: e["ts"])

    def waits(self):
        return unanswered(self.feed.events, self.journal.events, lambda name: self.agents.sessions.get(name) or {})

    def state(self, name, waits, now):
        """Key of STATUS: what Herdr says, and for an agent that ended its turn also why it is quiet."""
        def herdr(n):
            a = self.agents.by_name.get(n)
            st = (a.get("agent_status") or "unknown") if a else "offline"
            if st in ("idle", "done") and n in asks:
                return "blocked"
            return "limit" if st in ("idle", "done", "unknown") and self.agents.limits.get(n) else st
        asks = {e["from"] for e in self.problems.open()}  # has told the user about a serious problem: waits for the decision
        st = herdr(name)
        if st not in ("idle", "done"):
            return st
        if name in waits:
            seen, todo = {name}, [b for b, _ in waits[name]]
            while todo:  # is anybody at the other end of the chain at work, or asking the user?
                n = todo.pop()
                if n in seen:
                    continue
                seen.add(n)
                if herdr(n) == "offline":
                    continue
                if herdr(n) in ("working", "blocked", "limit", "unknown") or n not in self.names:  # another team: can't tell
                    return "waiting"
                todo += [b for b, _ in waits.get(n, [])]
            return "stuck" if now - max(ts for _, ts in waits[name]) > STUCK_S else "waiting"
        return "cleared" if (self.agents.sessions.get(name) or {}).get("cleared") else st

    def debts(self, waits, states):
        """{agent: [(who is stuck on it, since), ...]}: the agents at the end of the chains, the ones that wait for nobody
        themselves. In a loop it is the one that was asked last. An agent that is not running can't be reminded."""
        found = {}
        for name in self.names:
            if states[name] != "stuck":
                continue
            seen, todo = set(), [name]
            while todo:
                n = todo.pop()
                if n not in seen:
                    seen.add(n)
                    todo += [b for b, _ in waits.get(n, [])]
            ends = [n for n in seen if n not in waits] or [max((ts, b) for n in seen for b, ts in waits[n])[1]]
            for b in ends:
                if b in self.agents.by_name:
                    found[b] = [(a, ts) for a, w in waits.items() for whom, ts in w if whom == b]
        return found

    def remind(self, waits, states, now):
        """Write to the agent that others are stuck on, once it has been quiet for a minute."""
        for n in self.names:
            if self.status(n) == "working":
                self.worked[n] = now
            if self.status(n) in ("idle", "done"):
                self.quiet.setdefault(n, now)
            else:
                self.quiet.pop(n, None)
        if now - self.checked < 3 or self.sending and self.sending.is_alive():
            return
        self.checked = now
        for name, who in self.debts(waits, states).items():
            asked = max(ts for _, ts in who)
            if (now - max(asked, self.quiet.get(name, now)) < STUCK_S
                    or now - max(asked, self.worked.get(name, 0)) > REMIND_TTL
                    or not remind_due(self.reminders.events, name, asked, now)
                    or self.draft is not None and self.picked == name  # the user is writing to it right now
                    or self.left(name)):
                continue
            text = self.reminder(name, who, name in waits, now)
            self.sending = threading.Thread(target=self.send_reminder, args=(name, asked, text, now), daemon=True)
            self.sending.start()
            return  # one at a time

    def left(self, name):
        """Is it quiet because the user has stopped it or cleared it with its work open? Then it waits for the user."""
        last = next((e for e in reversed(self.journal.events) if e["from"] == name), {})
        if last.get("open") == "cleared" and (self.agents.sessions.get(name) or {}).get("cleared"):
            return True
        return interrupted(((self.agents.by_name.get(name) or {}).get("agent_session") or {}).get("value") or "")

    def reminder(self, name, who, waiting, now):
        """The text says it all: the agent may have been cleared since, and those started earlier don't know the rule."""
        parts = []
        for a, ts in who:
            e = next(e for e in reversed(self.feed.events) if (e["from"], e["to"], e["ts"]) == (a, name, ts))
            parts.append(f'"{a}" has been waiting for your answer for {ago(now - ts)}. It wrote to you:\n{cut(e["text"], 1500)}')
        return "\n\n".join(
            ["[reminder] An automatic message of the team graph: other agents are stuck, because you ended your turn without "
             "answering them."] + parts + [
                ("You also wait for an answer, so neither of you goes on: answer what you can now. " if waiting else "")
                + "Finish what is asked, if it is not finished, and send the result: "
                f'herdr agent prompt <name> "[from {name}] <text>". If you have answered already or can\'t do it, tell them so in '
                "one line. If you wait for the user's decision or for a running command, just end your turn, don't decide for the "
                "user. Don't reply to this reminder itself."])

    def send_reminder(self, name, asked, text, now):
        if taken(name):  # the user is writing to it or has a question to answer there: the next check tries again
            return
        path = reminders_path(self.team)
        os.makedirs(LOGS, exist_ok=True)
        with open(path, "a", encoding="utf-8") as f:
            fcntl.flock(f, fcntl.LOCK_EX)  # the same team may be open in two graphs: one of them writes
            log = Feed(path)
            log.poll()
            if not remind_due(log.events, name, asked, now):
                return
            problem = tell("prompt", name, text)
            f.write(json.dumps({"ts": round(now, 3), "from": "graph", "to": name, "asked": asked,
                                "text": f"not delivered: {problem}" if problem else text}, ensure_ascii=False) + "\n")

    def tick(self, now):
        problems = self.problems.poll(now)
        picked = self.items[self.sel] if self.sel is not None and self.sel < len(self.items) else None
        new = self.feed.poll()
        done = self.journal.poll() + self.reminders.poll()
        for e in done:
            e["_seen"] = now
        for e in new:
            e["_seen"] = now
            self.place(e)
            a, b = self.node[e["from"]], self.node[e["to"]]
            if a != b:
                self.packets.append({"a": a, "b": b, "t0": now, "text": clean(e["text"])})
        if new or done or problems:
            self.items = self.everything()
            if self.sel is not None:  # keep the picked line picked
                self.sel = next((i for i, e in enumerate(self.items) if e is picked or picked and "problem" in e
                                 and e["problem"] == picked.get("problem")), 0)
        self.packets = [p for p in self.packets if now - p["t0"] < max(LABEL_S, FLY + FLASH_S)]

    def layout(self, w, gy0, gy1, now):
        bh, lw = 7, min(32, w - 2)
        lead, rest = self.names[0], self.names[1:]
        boxes = {lead: ((w - lw) // 2, gy0, lw, bh)}
        y = max(gy1 - bh, gy0 + bh + 3)
        if rest:
            col = w // len(rest)
            bw = max(12, min(30, col - 2))  # ponytail: one row of members; past ~5 of them the boxes get cramped
            for i, n in enumerate(rest):
                boxes[n] = (col * i + (col - bw) // 2, y, bw, bh)
        # other teams: on the sides, between the lead and the members, right first
        gw, mid = max(16, min(28, w // 3)), (gy0 + bh + y) // 2 - bh // 2
        active = [k for k in self.guests if now - self.last[k] < GUEST_TTL]
        for i, key in enumerate(active):  # ponytail: past ~4 teams they stack below the graph
            boxes[key] = (w - gw - 1 if i % 2 == 0 else 1, mid + (i // 2) * (bh + 1), gw, bh)
        return boxes

    def render(self, w, h, now):
        self.tick(now)
        cv = Canvas(w, h)
        graph_h = min(h - 7, max(16, h // 2))
        gy0, gy1 = 2, 2 + graph_h
        boxes = self.boxes = self.layout(w, gy0, gy1, now)
        center = {n: ((x + bw / 2) * 2, (y + bh / 2) * 4) for n, (x, y, bw, bh) in boxes.items()}

        waits = self.waits()
        states = {n: self.state(n, waits, now) for n in self.names}
        if self.reminding:
            self.remind(waits, states, now)
        self.draw_header(cv, w, now)

        # links: a faint dotted one from the lead to every teammate, a line that fades out under each message,
        # and an arrow from an agent that waits to the one it waits for
        spans = {}

        def link(a, b, col, step=1):
            key = tuple(sorted((a, b)))
            u0, u1 = spans[key] = spans.get(key) or span(center[key[0]], center[key[1]], boxes[key[0]], boxes[key[1]])
            p0, p1 = center[key[0]], center[key[1]]
            steps = int(math.dist(p0, p1) * (u1 - u0)) + 1
            for k in range(0, steps + 1, step):
                cv.dot(*lerp(p0, p1, u0 + (u1 - u0) * k / steps), col)
            return (u0, u1) if key[0] == a else (1 - u1, 1 - u0)
        for n in self.names[1:]:
            link(self.names[0], n, FAINT, 3)
        for p in self.packets:
            if p["a"] in boxes and p["b"] in boxes:
                link(p["a"], p["b"], mix(mix(FAINT, self.color[p["a"]], 0.6), FAINT, (now - p["t0"]) / LABEL_S))
        arrows = []
        for n in self.names:
            for whom, since in waits.get(n, []) if states[n] in ("waiting", "stuck") else []:
                to = self.node.get(whom, whom)
                if to not in boxes or to == n:
                    continue
                late = 1 if states[n] == "stuck" else (now - since) / LONG_S
                col = mix(STATUS["waiting"][2], STATUS["stuck"][2], late)
                u0, u1 = link(n, to, mix(col, FAINT, 0.25 + 0.2 * math.sin(now * 3)))
                dx, dy = (center[to][0] - center[n][0]) / 2, (center[to][1] - center[n][1]) / 4
                head = ("▼" if dy > 0 else "▲") if abs(dy) * 2 >= abs(dx) else ("▶" if dx > 0 else "◀")
                # the time stands nearer to the one who waits: in a loop both arrows keep their own; none on a short link
                room = (abs(dx) if head in "▶◀" else abs(dy) * 6) * (u1 - u0)
                text = ago(now - since)
                arrows.append((lerp(center[n], center[to], u1), head, lerp(center[n], center[to], u0 + (u1 - u0) * 0.35),
                               text if room >= 3 * len(text) + 6 else "", col))

        # packets: a glowing head with a fading tail, from sender to receiver
        heads = []
        for p in self.packets:
            a, b = p["a"], p["b"]
            if a not in center or b not in center:
                continue
            key = tuple(sorted((a, b)))
            u0, u1 = spans.get(key) or span(center[a], center[b], boxes[a], boxes[b])
            if key[0] != a:  # the stored span runs the other way
                u0, u1 = 1 - u1, 1 - u0
            age, c = now - p["t0"], self.color[a]
            if age < FLY:
                for k in range(8, 0, -1):
                    q = lerp(center[a], center[b], u0 + (u1 - u0) * ease((age - k * 0.04) / FLY))
                    if age - k * 0.04 > 0:
                        cv.dot(q[0], q[1], mix(c, FAINT, k / 9))
                        cv.dot(q[0] + 1, q[1], mix(c, FAINT, k / 9))
                heads.append((lerp(center[a], center[b], u0 + (u1 - u0) * ease(age / FLY)), c, now))
        cv.flush_dots()
        for (hx, hy), head, (tx, ty), text, col in arrows:
            if text:
                cv.put(int(tx // 2) - (len(text) + 2) // 2, int(ty // 4), f" {text} ", col, True)
            cv.put(int(hx // 2), int(hy // 4), head, col, True)

        # labels: the first words of each message, fading out near the middle of its link
        for p in self.packets:
            a, b = p["a"], p["b"]
            if a not in center or b not in center or now - p["t0"] >= LABEL_S:
                continue
            m = lerp(center[a], center[b], 0.5)
            label = '"' + cut(p["text"], max(8, min(28, w // 3))) + '"'
            fade = max(0.0, (now - p["t0"] - (LABEL_S - 1.5)) / 1.5)
            cv.put(int(m[0] // 2) - len(label) // 2, int(m[1] // 4) - 1, label, mix(self.color[a], FAINT, fade))

        for n, b in boxes.items():
            if n.startswith("@"):
                self.draw_guest(cv, n, b, now)
            else:
                self.draw_node(cv, n, b, now, states[n], waits.get(n, []))
        for (px, py), c, t in heads:
            cv.put(int(px // 2), int(py // 4), "●", mix(c, WHITE, 0.5 + 0.5 * math.sin(t * 20)), True)

        self.draw_feed(cv, w, gy1 + 1, h - 1, now)
        self.draw_keys(cv, w, h - 1, now)
        if self.modal:
            self.draw_modal(cv, w, h)
        elif self.confirm:
            self.draw_confirm(cv, w, h)
        return cv.frame()

    def draw_header(self, cv, w, now):
        cv.put(1, 0, "◆", mix(self.color[self.names[0]], WHITE, 0.3 + 0.3 * math.sin(now * 2)), True)
        cv.put(3, 0, f"herdr · {self.team}", TEXT, True)
        hour = sum(1 for e in self.feed.events if now - e["ts"] < 3600)
        info = f"{hour} in the last hour  {datetime.fromtimestamp(now):%H:%M:%S}"
        cv.put(w - len(info) - 1, 0, info, DIM)
        self.draw_usage(cv, len(self.team) + 13, w - len(info) - 3, now)
        if now < self.notice[1]:
            cv.put(3, 1, cut(self.notice[0], w - 4), STATUS["blocked"][2])
        elif self.problems.open():  # stays until it is solved; a click opens it
            first, *more = self.problems.open()
            text = f"⚠ {first['from']}: {clean(first['text'])}"
            more = f" (+{len(more)})" if more else ""
            cv.put(3, 1, cut(text, w - 4 - len(more)) + more, STATUS["stuck"][2], True)

    def draw_usage(self, cv, x, end, now):
        """How much of the subscription's limits is used; from 90% also when the window is over."""
        for key, name in (("five_hour", "5h"), ("seven_day", "7d")):
            w = self.agents.usage.get(key)
            if not w or w["resets"] <= now:
                continue
            col = SUB if w["pct"] < 75 else (250, 179, 135) if w["pct"] < 90 else (243, 139, 168)
            text = f"{name} {math.floor(w['pct'])}%"
            if w["pct"] >= 90:
                text += f" until {datetime.fromtimestamp(w['resets']):{'%H:%M' if w['resets'] - now < 86400 else '%d.%m %H:%M'}}"
            if x + len(text) > end:
                return
            cv.put(x, 0, text, col)
            x += len(text) + 3

    def draw_node(self, cv, name, box, now, st, waits):
        x, y, bw, bh = box
        a = self.agents.by_name.get(name)
        icon, label, scol = STATUS.get(st, STATUS["unknown"])
        c = self.color[name]
        if st == "working":
            icon = SPIN[int(now * 12) % len(SPIN)]
            border = mix(scol, WHITE, 0.2 + 0.2 * math.sin(now * 5))
        elif st in ("blocked", "stuck"):
            border = scol if int(now * 2.5) % 2 else mix(scol, FAINT, 0.6)
        elif st == "offline":
            border = FAINT
        else:
            border = mix(scol, FAINT, 0.35)
        border = mix(border, WHITE, self.flash(name, now))
        picked = name == self.picked
        cv.box(x, y, bw, bh, mix(border, WHITE, 0.4) if picked else border, dashed=st == "offline", heavy=picked)
        number = self.names.index(name) + 1
        if number < 10:  # the key that picks it
            cv.put(x + 2, y, f" {number} ", WHITE if picked else SUB, picked)
        inner = bw - 4
        right = f"{label} {icon}" if inner >= len(name) + len(label) + 3 else icon
        cv.put(x + 2, y + 1, cut(name, inner - len(right) - 1), c, True)
        cv.put(x + bw - 2 - len(right), y + 1, right, scol)
        title, tcol = clean((a or {}).get("terminal_title_stripped") or ""), SUB
        if st in ("waiting", "stuck"):  # whom it waits for, and since when
            since = " · " + ago(now - waits[0][1])
            whom = ", ".join(b for b, _ in waits)
            title, tcol = cut(("waits for " if inner >= len(whom + since) + 10 else "→ ") + whom, inner - len(since)) + since, scol
        elif st == "limit":
            title, tcol = clean(self.agents.limits[name].get("text") or "") or title, scol
        elif st == "cleared":  # what it did last: the whole summary is in the feed below
            last = next((e for e in reversed(self.journal.events) if e["from"] == name), None)
            title = clean(str(last["text"]).strip().splitlines()[0]) if last and str(last["text"]).strip() else "new session"
        cv.put(x + 2, y + 2, cut(title, inner), tcol)
        sub = clean(((a or {}).get("tokens") or {}).get("subagents") or "")
        self.draw_branch(cv, x + 2, y + 3, inner, name if a else None, sub)
        self.draw_changes(cv, x + 2, y + 4, inner, name)
        self.draw_ctx(cv, x + 2, y + 5, inner, name if a else None)
        if self.full(name):
            text = " ⚠ clear context " if bw > 20 else " ⚠ "
            cv.put(x + 2, y + bh - 1, text, STATUS["blocked"][2] if int(now * 2.5) % 2 else STATUS["stuck"][2], True)

    def full(self, name):
        """Is it time to clear the agent's context?"""
        return name in self.agents.by_name and ((self.agents.status.get(name) or {}).get("ctx") or 0) >= CTX_WARN

    def draw_changes(self, cv, x, y, width, name):
        """How much the agent has changed; orange when another agent has changed the same files."""
        c, others = self.agents.changes.get(name), self.agents.overlaps.get(name)
        if not c:
            return
        if not c["files"]:
            cv.put(x, y, cut("no changes", width), FAINT)
            return
        files = f"{c['files']} file{'s' if c['files'] > 1 else ''}"
        parts = [("⚠ " + files, STATUS["blocked"][2]) if others else (files, SUB)]
        parts += [(f" {sign}{short(c[k])}", col) for k, sign, col in (("added", "+", (166, 227, 161)), ("deleted", "−", (243, 139, 168))) if c[k]]
        for text, col in parts:
            cv.put(x, y, cut(text, width), mix(col, FAINT, 0.4) if c["committed"] else col, bool(others))
            x, width = x + len(text), width - len(text)
        note = "also " + ", ".join(others) if others else "committed" if c["committed"] else ""
        if width > len(note) or others and width > 5:
            cv.put(x + 1, y, cut(note, width - 1), STATUS["blocked"][2] if others else DIM)

    def draw_branch(self, cv, x, y, width, name, extra=""):
        branch = (self.agents.status.get(name) or {}).get("branch") if name else None
        text = f"⎇ {branch}" if branch else ("⎇ no git" if name in self.agents.status else "")
        cv.put(x, y, cut(text, width), (166, 227, 161) if branch else DIM)
        if extra and len(text) + 2 + len(extra) <= width:
            cv.put(x + width - len(extra), y, extra, DIM)

    def draw_ctx(self, cv, x, y, width, name):
        """Context use: a bar with the percent from the statusLine, else the token count from the transcript."""
        st = (self.agents.status.get(name) or {}) if name else {}
        if st.get("ctx") is not None:
            pct = max(0, min(100, st["ctx"]))
            col = (166, 227, 161) if pct < 50 else (249, 226, 175) if pct < 75 else (250, 179, 135) if pct < 90 else (243, 139, 168)
            label = f" {'≈' if st.get('estimate') else ''}{pct}%"
            bar_w = max(3, min(10, width - len(label)))
            full = round(bar_w * pct / 100)
            cv.put(x, y, "▰" * full, col)
            cv.put(x + full, y, "▱" * (bar_w - full), FAINT)
            cv.put(x + bar_w, y, label, col, True)
        elif st.get("tokens"):
            cv.put(x, y, cut(f"context ≈{round(st['tokens'] / 1000)}k", width), SUB)
        else:
            cv.put(x, y, cut("context —" if name else "", width), DIM)

    def flash(self, node, now):
        """1 right when a packet lands on the node, fading to 0."""
        return max((1 - (now - p["t0"] - FLY) / FLASH_S for p in self.packets
                    if p["b"] == node and FLY <= now - p["t0"] < FLY + FLASH_S), default=0)

    def draw_guest(self, cv, key, box, now):
        """Another team: its name in the frame, the agents that talked to this team, the busiest one's state."""
        x, y, bw, bh = box
        names = self.guests[key]
        live = [self.agents.by_name[n] for n in names if n in self.agents.by_name]
        rank = ("blocked", "working", "done", "idle", "unknown")
        states = [a.get("agent_status") or "unknown" for a in live] or ["offline"]
        st = min(states, key=lambda s: rank.index(s) if s in rank else len(rank))
        icon, label, scol = STATUS.get(st, STATUS["unknown"])
        if st == "working":
            icon = SPIN[int(now * 12) % len(SPIN)]
        c = self.color[key]
        border = mix(c, FAINT, 0.2 if st == "working" else 0.5)
        if st == "blocked" and int(now * 2.5) % 2:
            border = scol
        cv.box(x, y, bw, bh, mix(border, WHITE, self.flash(key, now)), dashed=st == "offline")
        inner = bw - 4
        cv.put(x + 1, y, cut(f" ◇ {key[1:]} ", bw - 2), c, True)
        right = f"{label} {icon}" if inner >= len(label) + 8 else icon
        cv.put(x + 2, y + 1, cut(", ".join(names), inner - len(right) - 1), c, True)
        cv.put(x + bw - 2 - len(right), y + 1, right, scol)
        cv.put(x + 2, y + 2, cut(clean(live[0].get("terminal_title_stripped") or "") if live else "", inner), SUB)
        first = next((n for n in names if n in self.agents.by_name), None)
        self.draw_branch(cv, x + 2, y + 3, inner, first)
        self.draw_changes(cv, x + 2, y + 4, inner, first)
        self.draw_ctx(cv, x + 2, y + 5, inner, first)

    def target_color(self, e):
        if "problem" in e:
            return STATUS["cleared" if e["solved"] else "stuck"][2]
        return STATUS["cleared"][2] if e.get("done") else self.color.get(e["to"], SUB)

    def draw_feed(self, cv, w, fy, h, now):
        title = " messages, ✓ finished tasks "
        cv.put(0, fy, "──" + title + "─" * max(0, w - len(title) - 2), FAINT)
        cv.put(2, fy, title, SUB, True)
        rows, ev = h - fy - 1, self.items
        self.rows = []
        if rows <= 0:
            return
        if not ev:
            cv.put(2, fy + 1, "all quiet: team messages and finished tasks will show up here", DIM)
            return
        per = 2 if w < 70 else 1  # narrow pane: the text goes on its own line
        cap = max(1, rows // per)
        if self.sel is None:
            self.top = max(0, len(ev) - cap)
        else:
            self.sel = min(self.sel, len(ev) - 1)
            self.top = min(max(self.top, self.sel - cap + 1), self.sel)
        nw = min(16, max(5, *(len(n) for n in self.node)))  # 5: "graph", which sends the reminders
        for r, e in enumerate(ev[self.top:self.top + cap]):
            yy, picked = fy + 1 + r * per, self.top + r == self.sel
            self.rows.append((yy, yy + per - 1, self.top + r))
            cf, ct = self.color.get(e["from"], SUB), self.target_color(e)
            age = now - e.get("_seen", 0)
            cv.put(0, yy, "›" if picked else " ", WHITE, True)
            cv.put(2, yy, datetime.fromtimestamp(e["ts"]).strftime("%H:%M:%S"), TEXT if picked else DIM)
            x = 12
            cv.put(x, yy, cut(e["from"], nw).rjust(nw), cf, True)
            cv.put(x + nw + 1, yy, " ◌" if e.get("open") else " ✓" if e.get("done") or e.get("solved") else " ⚠" if "problem" in e else "━▶", ct if e.get("done") or "problem" in e else mix(cf, ct, 0.5))
            cv.put(x + nw + 4, yy, cut(("open" if e.get("open") else "done") if e.get("done") else e["to"], nw).ljust(nw), ct, True)
            x += 2 * nw + 6
            if per == 2:
                x, yy = 4, yy + 1
            shown = cut(clean(e["text"]), w - x - 1)
            if age < TYPE_S:
                shown = shown[:int(len(shown) * age / TYPE_S)] + "▌"
            cv.put(x, yy, shown, TEXT if picked or age < 8 else SUB, picked)

    def draw_keys(self, cv, w, y, now):
        """The bottom line: what the keys do now. While a message is typed, the message itself."""
        name, col = self.picked, self.color[self.picked]
        if self.draft is not None:
            title, keys = f"to {name}:", [("Enter", "send"), ("Esc", "cancel")]
        elif self.modal:
            title, keys = "", [("↑↓", "scroll"), ("Esc", "close")]
        elif self.confirm:
            title, keys = "", [("Enter", "clear"), ("Esc", "cancel")]
        elif self.sel is not None:
            title, keys = "", [("Enter", "read it"), ("↑↓", "another line"), ("Esc", "back to the agents")]
        else:
            title, keys = name, [("d", "git diff"), ("m", "message"), ("c", "clear context")]
            if self.status(name) == "working":
                keys.append(("x", "stop it"))
            if len(self.names) > 1:
                keys.append((f"←→ 1-{min(9, len(self.names))}", "another agent"))
            keys += [("↑↓", "read the feed"), ("q", "quit")]
        cv.put(0, y, " " * w)
        cv.put(1, y, title, col, True)
        x = len(title) + 3 if title else 1
        if self.draft is not None:
            hint = "   ".join(f"{k} - {what}" for k, what in keys)
            room = w - x - 2 - (len(hint) + 3 if w > x + len(hint) + 30 else 0)
            text = clean(self.draft.replace("\n", "⏎"), keep_spaces=True)
            text = text if len(text) < room else "…" + text[len(text) - room + 2:]
            cv.put(x, y, text + ("▌" if int(now * 2) % 2 else " "), TEXT)
            x = w - len(hint) - 1 if w > x + len(hint) + 30 else w
        for k, what in keys:
            if x + len(k) + len(what) + 3 >= w:
                break
            cv.put(x, y, k, WHITE, True)
            warn = k == "c" and self.full(name)
            cv.put(x + len(k), y, f" - {what}", STATUS["blocked"][2] if warn else SUB, warn)
            x += len(k) + len(what) + 6

    def draw_confirm(self, cv, w, h):
        """The question before a clearing, over the graph."""
        name, col = self.picked, STATUS["blocked"][2]
        mw = max(20, min(w - 4, 60))
        text = f"{name} will forget this conversation. First it writes down in the journal what is not finished."
        if self.status(name) == "working":
            text = f"{name} is working now: it will stop its task. " + text
        lines = textwrap.wrap(text, mw - 6)
        mh = len(lines) + 6
        x, y = (w - mw) // 2, max(0, (h - mh) // 2)
        cv.box(x, y, mw, mh, col, heavy=True)
        cv.put(x + 3, y + 1, cut(f"⚠ Clear the context of {name}?", mw - 6), col, True)
        for r, line in enumerate(lines):
            cv.put(x + 3, y + 3 + r, line, TEXT)
        cv.put(x + 3, y + mh - 2, cut("Enter - clear   Esc - cancel", mw - 6), WHITE, True)

    def draw_modal(self, cv, w, h):
        ev = self.items
        if not ev:
            self.modal = False
            return
        e = ev[self.sel if self.sel is not None else -1]
        mw = max(20, min(w - 4, 100))
        inner = mw - 4
        lines = []
        for para in str(e["text"]).splitlines() or [""]:
            lines += [clean(s, keep_spaces=True) for s in textwrap.wrap(para, inner)] or [""]
        if e.get("solved"):
            lines += [""] + textwrap.wrap(clean(f"Solved by {e['solved'].get('agent')}: {e['solved'].get('text') or 'no details'}"), inner)
        if e.get("done"):
            lines += [""] + textwrap.wrap(clean(" · ".join(x for x in (
                f"⎇ {e['branch']}" if e.get("branch") else "", f"session {e['session']}" if e.get("session") else "") if x)), inner)
        mh = max(6, min(h - 2, len(lines) + 5))
        room = mh - 5
        self.mscroll = min(self.mscroll, max(0, len(lines) - room))
        x0, y0 = (w - mw) // 2, (h - mh) // 2
        cf, ct = self.color.get(e["from"], SUB), self.target_color(e)
        cv.box(x0, y0, mw, mh, cf)
        cv.put(x0 + 2, y0 + 1, e["from"], cf, True)
        cv.put(x0 + 3 + len(e["from"]), y0 + 1, " ◌" if e.get("open") else " ✓" if e.get("done") or e.get("solved") else " ⚠" if "problem" in e else "━▶", ct if e.get("done") or "problem" in e else mix(cf, ct, 0.5))
        cv.put(x0 + 6 + len(e["from"]), y0 + 1, ("still open, " + ("compacted" if e["open"] == "compacted" else "cleared by you") if e.get("open") else "done") if e.get("done") else e["to"], ct, True)
        stamp = datetime.fromtimestamp(e["ts"]).strftime("%d.%m %H:%M:%S")
        cv.put(x0 + mw - 2 - len(stamp), y0 + 1, stamp, DIM)
        for r, line in enumerate(lines[self.mscroll:self.mscroll + room]):
            cv.put(x0 + 2, y0 + 3 + r, line, TEXT)
        more = len(lines) - self.mscroll - room
        cv.put(x0 + 2, y0 + mh - 2, (f"↓ {more} more lines · " if more > 0 else "") + "Esc to close", DIM)


# ── terminal ──────────────────────────────────────────────────────────────────────────────────────────

PASTE, PASTED = "\x1b[200~", "\x1b[201~"  # a paste comes between them, with newlines that are not the key Enter
KEYS = re.compile(r"\x1b\[200~(.*?)\x1b\[201~|\x1b([\x7f\b])|\x1b\[<(\d+);(\d+);(\d+)([Mm])|\x1b[\[O]([ABCDZ])|\x1b\[[\d;:?]*[A-Za-z~]|(.)", re.S)
CUT_KEY = re.compile(r"\x1b\[200~(?:(?!\x1b\[201~).)*$|\x1b\[[<\d;:?]*$", re.S)  # the rest of it comes with the next read
ARROWS = {"A": "UP", "B": "DOWN", "C": "RIGHT", "D": "LEFT", "Z": "BACKTAB"}


def keys(data):
    """Pressed keys; a left click is (column, line), the wheel works as the arrows."""
    out = []
    for paste, word, button, x, y, act, arrow, char in KEYS.findall(data):
        if paste:
            out.append(PASTE + paste)
        elif word:  # Option+Backspace: the same as Ctrl+W
            out.append("\x17")
        elif arrow:
            out.append(ARROWS[arrow])
        elif button in ("64", "65"):
            out.append("UP" if button == "64" else "DOWN")
        elif button:
            out += [(int(x) - 1, int(y) - 1)] if button == "0" and act == "M" else []
        elif char:  # the other keys, such as Page Up, are not used
            out.append(char)
    return out


def view(team):
    import termios
    import tty
    v = View(team)
    fd = sys.stdin.fileno() if sys.stdin.isatty() else None
    old = termios.tcgetattr(fd) if fd is not None else None
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    sys.stdout.write("\x1b[?1049h\x1b[?25l\x1b[?1000h\x1b[?1006h\x1b[?2004h")
    size, running, rest, decode = None, True, "", codecs.getincrementaldecoder("utf-8")("ignore").decode
    try:
        if fd is not None:
            tty.setcbreak(fd)
        while running:
            w, h = shutil.get_terminal_size((80, 40))
            if (w, h) != size:
                size = (w, h)
                sys.stdout.write("\x1b[2J")
            sys.stdout.write(v.render(w, h, time.time()))
            sys.stdout.flush()
            if fd is None:
                time.sleep(1 / FPS)
            elif select.select([fd], [], [], 1 / FPS)[0]:
                data = rest + decode(os.read(fd, 1024))
                rest = (CUT_KEY.search(data) or [""])[0]
                for k in keys(data[:len(data) - len(rest)]):
                    running = v.key(k) and running
    except KeyboardInterrupt:
        pass
    finally:
        if old is not None:
            termios.tcsetattr(fd, termios.TCSADRAIN, old)
        sys.stdout.write("\x1b[?2004l\x1b[?1006l\x1b[?1000l\x1b[0m\x1b[?25h\x1b[?1049l")
        sys.stdout.flush()


def my_team():
    pane = os.environ.get("HERDR_PANE_ID")
    try:
        out = subprocess.run([HERDR, "agent", "list"], capture_output=True, text=True, timeout=10).stdout
        name = next((a.get("name") for a in json.loads(out)["result"]["agents"] if a.get("pane_id") == pane), None)
    except (OSError, ValueError, KeyError, subprocess.SubprocessError):
        name = None
    if team_of(name):
        return team_of(name)
    teams = sorted(os.listdir(TEAMS)) if os.path.isdir(TEAMS) else []
    return teams[0] if len(teams) == 1 else None


def open_pane(team):
    if os.environ.get("HERDR_ENV") != "1":
        sys.exit("agent-graph: run it from a Herdr pane")
    out = subprocess.run([HERDR, "pane", "split", "--current", "--direction", "right", "--no-focus"],
                         capture_output=True, text=True).stdout
    pane = json.loads(out)["result"]["pane"]["pane_id"]
    cmd = f"python3 {shlex.quote(os.path.abspath(__file__))} --team {shlex.quote(team)}"
    subprocess.run([HERDR, "pane", "run", pane, cmd], capture_output=True)
    print(pane)


def selftest():
    import tempfile
    global TEAMS, LOGS, WINDOWS
    cmd = ("herdr agent prompt search-web '[from search-lead] it'\\''s ok; (really)' && "
           "/opt/homebrew/bin/herdr agent prompt search-api \"[from search-lead] two\nlines\" --wait --timeout 1000")
    assert prompts(cmd) == [("search-web", "it's ok; (really)", False), ("search-api", "two\nlines", False)], prompts(cmd)
    assert prompts("herdr agent prompt a '[from b, reply needed] which one?'") == [("a", "which one?", True)]
    assert prompts("herdr agent wait search-web --until idle; herdr pane run w1:p2 'ls'") == []
    assert prompts("echo 'herdr agent prompt x y'") == []
    assert prompts("herdr agent prompt 'unterminated") == []
    rule = "\x1b[0m\x1b[38;2;136;136;136m" + "─" * 20 + "\x1b[0m"
    box = lambda line: "\n".join(["Done.", rule, line, rule, "  \x1b[0m\x1b[38;2;168;168;168mweb · ◑ 48%\x1b[0m"])
    assert typed(box("❯ ")) == typed(box('❯ \x1b[0m\x1b[2mTry "fix lint errors"\x1b[0m')) == ""
    assert typed(box("❯\xa0\x1b[0m\x1b[7mS\x1b[0m\x1b[2mend a message to try again\x1b[0m")) == ""  # after an API error
    assert typed(box("❯ \x1b[7mS\x1b[0mend it")) == "Send it" and typed(box("❯ go\x1b[7m \x1b[0m")) == "go"
    assert typed(box("❯ half a sentence")) == "half a sentence" and typed(box("❯ /cle")) == "/cle"
    assert typed(box("❯ two\n  lines")) == "two\n  lines"
    assert typed(box("❯ yes \x1b[38;2;168;168;168mand a hint\x1b[0m")) == "yes"
    assert typed(box("❯ \x1b[48;2;2;2;2mon a background\x1b[0m")) == "on a background"
    assert typed(box("! ")) == "!" and typed(box("! git push")) == "! git push"  # shell mode: a message would run as a command
    assert typed("\n".join(["❯ low pane", rule, "  web"])) == "low pane" and typed("❯ a line of the chat\nDone.") == ""
    assert typed(" \x1b[0m\x1b[38;2;177;185;249m❯ No, exit\x1b[0m\n   Yes, I trust this folder") == ""  # a menu, not the box
    # a question of Claude Code instead of the box: nothing may be typed there
    menu = " Do you want to proceed?\n ❯ 1. Yes\n   2. No\n\n tab to amend · ctrl+x r to report unwanted prompt · esc to cancel\n"
    last = "\n".join(["  3. Something else", "─" * 20, "❯ 4. Chat about this", "", "Enter to select · ↑/↓ to navigate · Esc to cancel", "─" * 20])
    wait = "\n".join(["─" * 20, "❯ ", "─" * 20, "Usage limit reached · limit resets 3:45pm", "Continuing automatically at 3:45pm · esc to cancel"])
    assert asking(menu) and asking(last) and asking("Ready to submit?\n\n❯ 1. Submit answers\n  2. Cancel\n")
    # a menu, the prompt search, any screen without the box
    settings = "\n".join(["─" * 20, "  Settings  Status  Config  Usage", "", "    Time format      auto ›", "", "  ↓ to navigate · esc to go back"])
    assert asking(settings) and asking(box("❯ ") + "\n  search prompts:   ⏵⏵ auto mode on") and asking("Trust this folder?")
    low = "\n".join(["❯", "─" * 20, "  web"])
    assert not any(asking(s) for s in (wait, "", "\n\n", low, box("❯ "), box("! ls"), box("❯ 1. my own list\n  2. two"), menu + box("❯ ")))
    text = 'The page says "sum of it", but it\'s (maybe) wrong; which one?\n\nEOF is not the end\n$x & `y`'
    for end, rest in (("'EOF'", ""), ('"EOF"', ""), ("EOF", " "), ("-'EOF'", "")):
        long = f'cd /x && herdr agent prompt a "$(cat <<{end}{rest}\n[from b, reply needed] {text}\nEOF\n)" && ls'
        assert prompts(long) == [("a", text, True)], prompts(long)
    assert prompts("herdr agent prompt a \"[from b] see: $(cat <<'E1'\nit's\nE1\n)\"\nherdr agent prompt c 'two'") == [
        ("a", "see: it's", False), ("c", "two", False)]
    # a heredoc that goes elsewhere is no message, and its quotes don't hide the one after it
    assert prompts("cat > n.md <<'EOF'\nit's herdr agent prompt x y\nEOF\nherdr agent prompt a '[from b] done'") == [("a", "done", False)]
    assert prompts("cat <<< 'x' && herdr agent prompt a 'b'") == [("a", "b", False)]
    assert prompts("herdr agent prompt a '[from b] run cat <<EOF > x\nhi\nEOF\nthen ls'") == [("a", "run cat <<EOF > x\nhi\nEOF\nthen ls", False)]
    assert [ctx_icon(p) for p in (0, 30, 50, 80, 95)] == ["○", "◔", "◑", "◕", "●"]
    here = os.path.dirname(os.path.abspath(__file__))
    assert git_branch(tempfile.gettempdir()) is None and git_branch("") is None
    if os.path.isdir(os.path.join(here, ".git")):
        assert git_branch(here)
    with tempfile.TemporaryDirectory() as tmp:
        TEAMS, LOGS = os.path.join(tmp, "herdr-team"), os.path.join(tmp, "graph")
        WINDOWS = os.path.join(LOGS, "windows.json")
        for n in ("t-a", "t-lead", "t-b"):
            os.makedirs(os.path.join(TEAMS, "t"), exist_ok=True)
            open(os.path.join(TEAMS, "t", n + ".md"), "w").close()
        assert members("t") == ["t-lead", "t-a", "t-b"] and team_of("t-a") == "t" and team_of("solo") is None
        hook = {"tool_input": {"command": "herdr agent prompt t-a '[from t-lead] hello' && herdr agent prompt x 'no'"}}
        log_hook("t-lead", hook)
        log_hook("t-lead", hook)  # retried after agent_blocked: one message
        log_hook("solo", {"tool_input": {"command": "herdr agent prompt t-a 'hi'"}})
        v = View("t", poll_agents=False)
        assert [(e["from"], e["to"], e["text"]) for e in v.feed.events] == [("t-lead", "t-a", "hello")], v.feed.events
        v.agents.by_name = {"t-lead": {"agent_status": "working", "terminal_title_stripped": "✳ task"},
                            "t-a": {"agent_status": "blocked", "tokens": {"subagents": "◐ Explore ×2"}}}
        v.agents.status = {"t-lead": {"branch": "feature-x", "ctx": 87}, "t-a": {"branch": None, "tokens": 101234}}
        log_hook("t-a", {"tool_input": {"command": "herdr agent prompt t-b 'reply'"}})
        now = time.time()
        for size in ((80, 40), (164, 56), (40, 14), (20, 9)):
            for dt in (0, 0.7, 1.6, 3.0, 5.0):
                assert v.render(*size, now + dt)
        assert len(v.packets) <= 1
        for k in ("UP", "UP", "\r", "DOWN", "\x1b", "DOWN", "q"):
            v.key(k)
            assert v.render(80, 40, now + 6)
        assert keys("\x1b[Ab\x1b[B\r") == ["UP", "b", "DOWN", "\r"]
        assert keys("\x1b[<0;5;7M\x1b[<0;5;7m\x1b[<65;1;1M\x1b") == [(4, 6), "DOWN", "\x1b"]
        assert keys("\x1b[C\x1b[D\x1b[Z\x1b[5~\x1b[1;5A2") == ["RIGHT", "LEFT", "BACKTAB", "2"]
        assert CUT_KEY.search("a\x1b[<0;5")[0] == "\x1b[<0;5" and not CUT_KEY.search("\x1b") and not CUT_KEY.search("\x1b[A")
        # why an agent is quiet: waits for an answer, nobody is on it, or its task is done and the session cleared
        def ask(a, b, text="which one?", prefix=", reply needed"):
            log_hook(a, {"tool_input": {"command": f"herdr agent prompt {b} '[from {a}{prefix}] {text}'"}})
            v.tick(time.time())

        def herdr(**status):
            v.agents.by_name = {n.replace("_", "-"): {"agent_status": s} for n, s in status.items()}

        def states(at):
            waits = v.waits()
            return [v.state(n, waits, at) for n in v.names]

        def frame(at):
            return re.sub(r"\x1b\[[^a-zA-Z]*[a-zA-Z]", "", v.render(120, 40, at))
        herdr(t_lead="idle", t_a="done", t_b="working")
        assert v.names == ["t-lead", "t-a", "t-b"] and states(now) == ["idle", "done", "working"]  # plain messages: no waits
        ask("t-lead", "t-a")
        ask("t-a", "t-b")
        later = time.time() + 630
        assert states(later) == ["waiting", "waiting", "working"]
        assert "waits for t-b · 10m" in frame(later) and "waiting ◷" in frame(later) and " 10m " in frame(later)
        herdr(t_lead="idle", t_a="done", t_b="blocked")  # the user has to decide: not stuck
        assert states(later) == ["waiting", "waiting", "blocked"]
        herdr(t_lead="idle", t_a="done", t_b="idle")  # t-b ended its turn without an answer
        assert states(later) == ["stuck", "stuck", "idle"] and states(time.time() + 5) == ["waiting", "waiting", "idle"]
        ask("t-b", "t-a", "and which one do you need?")  # a question in return: they wait for each other
        assert [b for b, _ in v.waits()["t-a"]] == ["t-b"] and [b for b, _ in v.waits()["t-b"]] == ["t-a"]
        assert states(later) == ["stuck"] * 3 and frame(later)
        assert re.search(r"│◀[^│]*▶│", frame(later))  # each arrow head touches the box it points at
        ask("t-a", "t-b", "the first", "")
        ask("t-b", "t-a", "here it is", "")
        assert set(v.waits()) == {"t-lead"}
        # the reminder goes to the end of the chain; in a loop, to the one asked last
        def owes(at):
            waits = v.waits()
            return {b: [a for a, _ in w] for b, w in v.debts(waits, {n: v.state(n, waits, at) for n in v.names}).items()}
        ask("t-a", "t-b", "which port?")
        herdr(t_lead="idle", t_a="done", t_b="idle")
        assert owes(later) == {"t-b": ["t-a"]} and owes(time.time()) == {}
        herdr(t_lead="idle", t_a="done", t_b="working")
        assert owes(later) == {}
        herdr(t_lead="idle", t_a="done")
        assert owes(later) == {}  # t-b is not running
        # it is sent after a quiet minute, then every ten, three times; not to an agent the user has stopped or cleared
        herdr(t_lead="idle", t_a="done", t_b="idle")
        real, told, start = globals()["tell"], [], time.time() + 100

        def at(seconds, view=None):
            view = view or v
            view.render(120, 40, start + seconds)
            if view.sending:
                view.sending.join()
            return len(told)
        globals()["tell"] = lambda *command: told.append(command)
        try:
            v.reminding = True
            assert [at(s) for s in (0, 50, 62, 70, 600, 665, 1270, 2000, 3000)] == [0, 0, 1, 1, 1, 2, 3, 3, 3]
            assert told[0][:2] == ("prompt", "t-b") and "which port?" in told[0][2] and "waiting for your answer for 2m" in told[0][2]
            assert "t-lead" not in told[0][2] and "You also wait" not in told[0][2]
            assert re.search(r"graph ━▶ t-b +\[reminder\]", frame(start + 3001))
            other = View("t", poll_agents=False)  # the graph is opened again: it knows what has been sent
            other.reminding, other.agents = True, v.agents
            assert [at(s, other) for s in (3010, 3100)] == [3, 3]
            os.remove(reminders_path("t"))
            late = View("t", poll_agents=False)  # a question of yesterday
            late.reminding, late.agents = True, v.agents
            assert [at(s, late) for s in (90000, 90100)] == [3, 3]

            def fresh_at(*seconds):
                view = View("t", poll_agents=False)
                view.reminding, view.agents = True, v.agents
                return [at(s, view) for s in seconds]
            home, os.environ["HOME"] = os.environ.get("HOME"), tmp  # expanduser looks there for the transcript
            try:
                os.makedirs(os.path.join(tmp, ".claude", "projects", "p"))
                v.agents.by_name["t-b"]["agent_session"] = {"value": "s-9"}
                with open(os.path.join(tmp, ".claude", "projects", "p", "s-9.jsonl"), "w") as f:
                    f.write(json.dumps({"type": "user", "message": {"content": [{"type": "text", "text": "[Request interrupted by user]"}]}})
                            + "\n" + json.dumps({"type": "system"}) + "\n")
                assert interrupted("s-9") and fresh_at(0, 70) == [3, 3]
                v.agents.by_name["t-b"].pop("agent_session")
                assert not interrupted("") and not interrupted("s-8")
            finally:
                os.environ.pop("HOME") if home is None else os.environ.update(HOME=home)
            assert fresh_at(0, 70) == [3, 4]
        finally:
            globals()["tell"], v.reminding = real, False
            v.agents.by_name["t-b"].pop("agent_session", None)
            v.reminders.events.clear()
            os.remove(reminders_path("t"))
        ask("t-b", "t-a", "what for?")
        assert owes(later) == {"t-a": ["t-lead", "t-b"]}
        ask("t-a", "t-b", "for tests", "")
        ask("t-b", "t-a", "done", "")
        # cleared by the user with its work open: it still waits for the answer
        ask("t-b", "t-a")
        journal = {"ts": time.time() + 0.1, "agent": "t-b", "session": "s-2", "branch": "", "text": "which one?", "open": "cleared"}
        assert "t-b" in v.waits()
        v.journal.events.append({**journal, "from": "t-b", "to": "journal", "done": True})
        assert "t-b" in v.waits()
        v.items = v.everything()
        assert re.search(r"t-b +◌ open +which one\?", frame(later))
        v.journal.events.pop()
        ask("t-a", "t-b", "that one", "")
        with open(os.path.join(TEAMS, "t", "journal.jsonl"), "a") as f:
            f.write(json.dumps({"ts": time.time() + 0.1, "agent": "t-b", "session": "s-1", "branch": "main@1",
                                "text": "built the thing\nmore"}) + "\n")
        with open(os.path.join(TEAMS, "t", "t-b.session.json"), "w") as f:
            json.dump({"ts": time.time() + 0.2, "cleared": True, "sessions": ["s-1"]}, f)
        v.agents.sessions = {"t-b": session_state("t-b")}
        v.sel = 0
        shown = frame(later)
        assert states(later) == ["stuck", "done", "cleared"], states(later)
        assert "cleared ✓" in shown and "built the thing" in shown
        assert v.items[-1]["done"] and v.sel == 0
        v.key((3, v.rows[-1][0]))  # a click on a line of the feed opens that line: here the finished task
        assert v.modal and "session s-1" in frame(later) and "⎇ main@1" in frame(later)
        v.key((0, 0))
        assert not v.modal
        # a serious problem: at the top until it is solved, its agent waits for the user, so whoever waits for it is not stuck
        os.makedirs(os.path.join(TEAMS, "t", "problems"))
        problem = {"id": 1, "ts": time.time() + 0.3, "agent": "t-a", "text": "The key has leaked\nRevoke it?"}

        def write(p):
            with open(os.path.join(TEAMS, "t", "problems", "1.json"), "w") as f:
                json.dump(p, f)
        write(problem)
        v.sel, shown = None, frame(later + 2)
        assert "⚠ t-a: The key has leaked" in shown.splitlines()[0] + shown and re.search(r"t-a +⚠ you", shown)
        assert states(later) == ["waiting", "blocked", "cleared"], states(later)
        assert owes(later) == {}  # no reminder either: it is the user's turn
        v.notice = ("", 0)
        v.key((5, 1))
        assert v.modal and "Revoke it?" in frame(later + 2)
        write({**problem, "solved": {"ts": 1, "agent": "t-lead", "text": "revoked"}})
        shown = frame(later + 4)
        assert v.modal and v.items[v.sel]["problem"] == 1 and "Solved by t-lead: revoked" in shown and "⚠ t-a" not in shown
        assert states(later) == ["stuck", "done", "cleared"] and owes(later) == {"t-a": ["t-lead"]}
        v.key("\x1b")
        v.sel = None
        # a click on an agent only picks it, then d asks Herdr for the window with the diff of the folder it works in
        repo, calls, said = os.path.join(tmp, "repo"), [], {"out": '{"result":{"type":"ok"}}', "code": 0}
        subprocess.run(f"git init -q -b main {repo} && git -C {repo} -c user.name=t -c user.email=t commit -qm i --allow-empty",
                       shell=True, check=True)
        real_run = subprocess.run
        screen = {}  # what herdr agent read shows of each agent
        subprocess.run = lambda args, **kw: (
            subprocess.CompletedProcess(args, 0, screen.get(args[3], ""), "") if args[:3] == [HERDR, "agent", "read"]
            else calls.append(args) or subprocess.CompletedProcess(args, said["code"], said["out"], "") if args[0] == HERDR
            else real_run(args, **kw))

        def click_d(name):
            (x, y, *_), before = v.boxes[name], (len(calls), v.busy)
            v.key((x + 1, y + 1))
            assert v.picked == name and v.sel is None and not v.modal and (len(calls), v.busy) == before
            v.key("d")
            v.busy.join()
            return v.notice[0]
        try:
            v.projects, v.agents.status["t-b"] = {"t-a": repo, "t-b": tmp}, {"cwd": repo}
            assert click_d("t-a") == click_d("t-b") == "" and not v.modal
            assert [c[c.index("--cwd") + 1] for c in calls] == [repo, repo] and calls[0][1:4] == ["plugin", "pane", "open"]
            assert "PATH=" + os.environ["PATH"] in calls[0]
            assert click_d("t-lead") == "t-lead: the folder of this agent is not known" and len(calls) == 2
            # the same with the keys: a number picks an agent, again or d opens the diff; ←→ pick too; ↑↓ go back to the feed
            for pressed, opened in (("3", 2), ("3", 3), (["\t", "RIGHT", "в"], 4), (["LEFT", "LEFT", "\r"], 5), ("9", 5)):
                for k in pressed:
                    v.key(k)
                    v.busy.join()
                assert len(calls) == opened, (pressed, len(calls))
            assert [c[c.index("--cwd") + 1] for c in calls[2:]] == [repo] * 3 and v.picked == "t-b" and v.sel is None
            assert "┏━ 3 ━" in frame(time.time()) and "╭─ 2 ─" in frame(time.time())
            v.key("UP")  # a line of the feed: Enter reads it, the agent stays picked for d
            v.key("\r")
            assert v.modal and v.picked == "t-b" and v.sel == len(v.items) - 1 and len(calls) == 5
            v.key("\x1b")
            v.key("\x1b")
            assert v.sel is None and v.picked == "t-b"
            fresh = View("t", poll_agents=False)  # the first agent is picked from the start
            fresh.projects = {"t-lead": repo}
            assert "┏━ 1 ━" in re.sub(r"\x1b\[[^a-zA-Z]*[a-zA-Z]", "", fresh.render(120, 40, time.time()))
            fresh.key("d")
            fresh.busy.join()
            assert len(calls) == 6 and "HERDR_TEAM_AGENT=t-lead" in calls[-1]
            assert not any(x.startswith("HERDR_TEAM_SCRIPT=") for x in calls[-1])  # an older herdr-team: no way to send comments
            # a message to the picked agent, typed in the bottom line; a paste keeps its newlines and does not send it
            def bottom():
                return re.split(r"\x1b\[40;1H", v.render(120, 40, time.time()))[1]

            def line():
                return re.sub(r"\x1b\[[^a-zA-Z]*[a-zA-Z]", "", bottom()).strip()
            said.update(out='{"result":{"type":"ok"}}', code=0)
            v.agents.by_name = {"t-lead": {"agent_status": "idle"}, "t-b": {"agent_status": "done"}}
            assert line() == "t-b  d - git diff   m - message   c - clear context   ←→ 1-3 - another agent   ↑↓ - read the feed   q - quit"
            del calls[:]
            for k in keys("ьпоправь q3 dd\x1b\x7f\x7f\x1b[200~\rотступ\x1b[201~"):
                v.key(k)
            assert v.draft == "поправь q3\nотступ" and line().startswith("to t-b:  поправь q3⏎отступ"), v.draft
            assert "Enter - send   Esc - cancel" in line() and not calls
            v.key((3, 3))
            v.key("\r")
            v.busy.join()
            assert calls == [[HERDR, "agent", "prompt", "t-b", "поправь q3\nотступ"]] and v.notice[0] == "sent to t-b"
            for k in "m-v\x1bm\r":  # Esc drops it, an empty one is not sent
                v.key(k)
            assert len(calls) == 1 and v.draft is None
            said.update(out='{"error":{"code":"agent_blocked","message":"blocked"}}', code=1)
            for k in "m-v\r":
                v.key(k)
            v.busy.join()
            assert calls[1][-1] == " -v" and "waiting for your decision" in v.notice[0] and v.draft == "-v"  # not lost
            v.key("\x1b")
            screen["t-b"] = "─────\n❯ half a sentence\n─────"  # the user is writing to it in its own pane
            for k in "mhi\r":
                v.key(k)
            v.busy.join()
            assert len(calls) == 2 and "started a message in its pane" in v.notice[0] and v.draft == "hi"
            v.key("\x1b")
            del screen["t-b"]
            # x stops it, if it is working
            said.update(out="", code=0)
            v.key("x")
            assert v.notice[0] == "t-b is not working now" and len(calls) == 2
            v.agents.by_name["t-b"]["agent_status"] = "working"
            assert "x - stop it" in line()
            v.key("ч")
            v.busy.join()
            assert calls[2:] == [[HERDR, "agent", "send-keys", "t-b", "esc"]] and v.notice[0].startswith("t-b is stopped")
            v.agents.by_name["t-b"]["agent_status"] = "done"
            # c clears its context, after a question; not when it is clean already
            v.key("c")
            assert "clean already" in v.notice[0] and not v.confirm
            v.agents.sessions = {}
            script = os.path.join(tmp, "herdr team")
            with open(script, "w") as f:
                f.write(f"#!/bin/sh\necho \"$*\" >> '{tmp}/asked'\n[ $3 = t-b ] || {{ echo 'it is not running' >&2; exit 1; }}\n")
            os.chmod(script, 0o755)
            for n in ("t-b", "t-lead"):
                with open(os.path.join(TEAMS, "t", n + ".settings.json"), "w") as f:
                    json.dump({"hooks": {"Stop": [{"hooks": [{"command": f"'{script}' --hook-stop 't' '{n}'"}]}]}}, f)
            v.key("с")
            assert line() == "Enter - clear   Esc - cancel" and "⚠ Clear the context of t-b?" in frame(time.time())
            assert "is working now" not in frame(time.time())
            v.agents.by_name["t-b"]["agent_status"] = "working"
            assert "t-b is working now: it will stop its task" in frame(time.time())
            v.agents.by_name["t-b"]["agent_status"] = "done"
            for size in ((164, 56), (40, 14), (20, 9)):
                assert v.render(*size, time.time())
            for no in ("\x1b", "d", (3, 3)):  # anything but Enter: no
                v.key(no)
                assert not v.confirm and v.picked == "t-b" and len(calls) == 3
                v.key("c")
            v.key("\x1b")
            assert "Clear the context" not in frame(time.time()) and not os.path.exists(os.path.join(tmp, "asked"))
            for k in "c\r":
                v.key(k)
            v.busy.join()
            assert v.notice[0].startswith("t-b writes down what is open")
            for k in "1c\r":
                v.key(k)
            v.busy.join()
            assert v.notice[0] == "t-lead: it is not running"
            with open(os.path.join(tmp, "asked")) as f:
                assert f.read() == "--clear t t-b\n--clear t t-lead\n"
            v.agents.status["t-lead"] = {"ctx": 80}
            assert "⚠ clear context" in frame(time.time()) and "\x1b[0;1;38;2;249;226;175m - clear context" in bottom()
            for k in "2c":
                v.key(k)
            assert v.notice[0] == "t-a is not running" and not v.confirm
            v.agents.by_name = {}
            said.update(out='{"error":{"code":"plugin_not_found"}}', code=1)
            assert "run ./install.sh" in click_d("t-a") and "run ./install.sh" in frame(time.time())
        finally:
            subprocess.run = real_run
        for size in ((164, 56), (40, 14), (20, 9)):
            assert v.render(*size, later)
        assert [ago(t) for t in (5, 600, 3700, 90000)] == ["just now", "10m", "1h 1m", "1d"] and session_state("nobody") == {}
        assert [short(n) for n in (12, 2014, 999600, 3400000)] == ["12", "2k", "1.0M", "3.4M"]
        # how much an agent has changed: new and staged files count too; the index is not touched, the agent may be committing
        def sh(cwd, script):
            real_run(["sh", "-ec", "git() { command git -c user.name=t -c user.email=t \"$@\"; }\n" + script], cwd=cwd, check=True)

        def seen(cwd):
            c = changes(cwd)
            return [c[k] for k in ("files", "added", "deleted", "committed")]
        assert changes(tmp) is None and changes("") is None and seen(repo) == [0, 0, 0, False]
        sh(repo, "printf '1\\n2\\n' > a; echo x > gone; git add .; git commit -qm a; echo 3 >> a; rm gone; mkdir -p d; printf 'n\\no' > d/new")
        assert seen(repo) == [3, 3, 1, False]
        index = os.path.join(repo, ".git", "index")
        os.utime(os.path.join(repo, "a"), (1, 1))
        before = os.stat(index).st_mtime_ns
        assert seen(os.path.join(repo, "d")) == [3, 3, 1, False] and os.stat(index).st_mtime_ns == before
        sh(repo, "git worktree add -q ../tree -b other; echo 4 > ../tree/a; echo y > ../tree/own; git switch -qc feature; git add .; git commit -qm b")
        assert seen(repo) == [3, 3, 1, True]  # all in the commits of the branch
        tree = os.path.join(tmp, "tree")
        both = {"t-a": changes(repo), "t-b": changes(tree), "t-lead": changes(repo)}
        assert overlaps(both) == {"t-a": ["t-b"], "t-b": ["t-a", "t-lead"], "t-lead": ["t-b"]}  # a in both; one folder: no
        v.agents.by_name, v.agents.changes, v.agents.overlaps = {n: {} for n in v.names}, both, {"t-b": ["t-a"]}
        shown = frame(time.time())
        assert "3 files +3 −1 committed" in shown and "⚠ 2 files +2 −2 also t-a" in shown, shown
        sh(tree, "git checkout -q a; git commit -qam c --allow-empty")
        assert overlaps({"t-a": changes(repo), "t-b": changes(tree)}) == {}
        v.agents.changes["t-a"] = {**both["t-a"], "files": 0}
        assert "no changes" in frame(time.time())
        # another team: team.tsv order wins, a message across teams lands in both logs and shows as a team node
        os.makedirs(os.path.join(TEAMS, "u"))
        for n in ("u-web", "u-boss"):
            open(os.path.join(TEAMS, "u", n + ".md"), "w").close()
        with open(os.path.join(TEAMS, "u", "team.tsv"), "w") as f:
            f.write("u-boss\t/p\trole\nu-web\t/q\trole\n")
        assert members("u") == ["u-boss", "u-web"]
        log_hook("t-lead", {"tool_input": {"command": "herdr agent prompt u-boss '[from t-lead] do it'"}})
        mine, theirs = View("t", poll_agents=False), View("u", poll_agents=False)
        assert mine.guests == {"@u": ["u-boss"]} and theirs.guests == {"@t": ["t-lead"]}, (mine.guests, theirs.guests)
        assert theirs.feed.events[-1]["text"] == "do it" and theirs.feed.events[-1]["from_team"] == "t"
        log_hook("t-a", {"tool_input": {"command": "herdr agent prompt u-boss 'more'"}})
        for size in ((80, 40), (164, 56), (40, 14)):
            for dt in (0, 0.7, 1.6, 3.0):
                assert theirs.render(*size, now + dt) and mine.render(*size, now + dt)
        assert theirs.guests == {"@t": ["t-lead", "t-a"]} and any(p["a"] == "@t" for p in theirs.packets)
        # a team silent for over an hour leaves the graph, its messages stay in the feed; a new message brings it back
        os.makedirs(os.path.join(TEAMS, "v"))
        open(os.path.join(TEAMS, "v", "v-x.md"), "w").close()
        with open(log_path("t"), "a") as f:
            f.write(json.dumps({"ts": now - 2 * GUEST_TTL, "from": "v-x", "to": "t-lead", "from_team": "v",
                                "to_team": "t", "text": "long ago"}) + "\n")
        old = View("t", poll_agents=False)
        assert set(old.guests) == {"@u", "@v"} and set(old.layout(80, 2, 30, now)) == {"t-lead", "t-a", "t-b", "@u"}
        assert old.render(80, 40, now) and old.feed.events[-1]["text"] == "long ago"
        log_hook("v-x", {"tool_input": {"command": "herdr agent prompt t-lead 'again'"}})
        assert old.render(80, 40, time.time()) and "@v" in old.layout(80, 2, 30, time.time())
        # the statusLine: percent from Claude Code, or computed from the current usage; state file only on change
        import contextlib
        import io
        os.environ["HERDR_PANE_ID"], calls = "w9:p9", []
        real_run = subprocess.run
        subprocess.run = lambda args, **kw: calls.append(args) or real_run(["true"]) if args[0] == HERDR else real_run(args, **kw)
        try:
            for data in ({"context_window": {"context_window_size": 1000000, "used_percentage": 12.6},
                          "workspace": {"current_dir": tmp}, "model": {"display_name": "Opus"}},
                         {"context_window": {"context_window_size": 200000, "used_percentage": None,
                                             "current_usage": {"input_tokens": 1000, "cache_read_input_tokens": 99000}},
                          "workspace": {"current_dir": tmp}},
                         {"context_window": {"context_window_size": 200000,
                                             "current_usage": {"input_tokens": 1000, "cache_read_input_tokens": 99000}},
                          "workspace": {"current_dir": tmp}}):
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    statusline(data)
                calls.append(out.getvalue().strip())
        finally:
            subprocess.run = real_run
            del os.environ["HERDR_PANE_ID"]
        reports = [c for c in calls if isinstance(c, list)]
        assert [c for c in calls if isinstance(c, str)] == ["○ 13% · Opus", "◑ 50%", "◑ 50%"], calls
        assert len(reports) == 2 and reports[1][-1] == "ctx=◑ 50%" and reports[1][-3] == "branch=", reports
        with open(status_path("w9:p9")) as f:
            assert json.load(f)["ctx"] == 50
        # with the name of the agent: who it is
        for name in ("t-lead", "t-a"):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                statusline({"workspace": {"current_dir": tmp}, "model": {"display_name": "Opus"}}, "t", name)
            calls.append(out.getvalue().strip())
        assert calls[-2:] == ["t-lead, lead of t · Opus", "t-a, team t · Opus"], calls[-2:]
        with open(WINDOWS, "w") as f:
            json.dump({"claude-opus-5-5[1m]": 1000000}, f)
        assert window_of("claude-opus-5-5") == 1000000 and window_of("claude-haiku-5-5") is None
        v.agents.status["t-a"] = {"branch": "main", "ctx": 27, "estimate": True, "tokens": 266000}
        assert v.render(80, 40, time.time())
        # usage limits: one account, so any agent's statusLine counts; an older number does not come back at once
        now = time.time()
        use = lambda pct, resets: {"five_hour": {"used_percentage": pct, "resets_at": resets}}
        for pct, resets, at, kept in ((40, now + 900, now, 40), (30, now + 900, now + 1, 40), (99, now - 9000, now + 2, 40),
                                      (41.5, now + 900, now + 3, 41.5), (30, now + 900, now + 700, 30), (2, now + 18900, now + 701, 2)):
            note_limits(use(pct, resets), at)
            assert limits_now(now)["five_hour"]["pct"] == kept, (pct, limits_now(now))
        note_limits(None, now)
        # the limit ends a turn: shown as such, nobody is stuck, and it is over some minutes after the reset
        failed = {"error": "rate_limit", "last_assistant_message": "You've hit your session limit · resets 3:45pm (Europe/Chisinau)"}
        limit_hook("t", "t-a", {"error": "server_error"}, now)
        limit_hook("t", "t-a", {"error": "rate_limit", "last_assistant_message": "API Error: Request rejected (429)"}, now)
        assert limit_of("t", "t-a", now) == {}
        note_limits(use(100, now + 19800), now + 800)
        limit_hook("t", "t-a", failed, now)
        assert limit_of("t", "t-a", now)["text"] == "resets 3:45pm" and limit_of("t", "t-a", now + 20000)
        assert limit_of("t", "t-a", now + 20200) == {}
        v.agents.by_name = {n: {"name": n, "agent_status": "idle"} for n in v.names}
        v.agents.limits, v.agents.usage = {"t-a": limit_of("t", "t-a", now)}, limits_now(now)
        old = now - 3000
        assert [v.state(n, {"t-lead": [("t-a", old)]}, now) for n in ("t-a", "t-lead")] == ["limit", "waiting"]
        shown = re.sub(r"\x1b\[[^A-Za-z]*[A-Za-z]", "", v.render(100, 40, now))
        assert "usage limit" in shown and "resets 3:45pm" in shown and "5h 100% until" in shown, shown
        v.agents.limits = {}
        assert v.state("t-lead", {"t-lead": [("t-a", old)]}, now) == "stuck"
    print("ok")


def main(argv):
    if argv[:1] == ["selftest"]:
        return selftest()
    if argv[:1] == ["statusline"]:
        try:
            return statusline(json.load(sys.stdin), *argv[1:3])
        except ValueError:
            return None
    if argv[:1] == ["typing"] and len(argv) == 2:  # herdr-team and the schedule ask before they type into a pane
        return print(taken(argv[1]) or "free")
    if argv[:1] == ["waits"] and len(argv) == 3:
        return print(*waits_for(argv[1], argv[2]), sep="\n")
    if argv[:1] == ["limited"] and len(argv) == 3:
        try:
            return limit_hook(argv[1], argv[2], json.load(sys.stdin), time.time())
        except ValueError:
            return None
    if argv[:1] == ["log"] and len(argv) == 2:
        try:
            return log_hook(argv[1], json.load(sys.stdin))
        except ValueError:
            return None
    team = argv[argv.index("--team") + 1] if "--team" in argv[:-1] else my_team()
    if not team or not members(team):
        sys.exit(f"agent-graph: no team (pass --team, one of: {', '.join(sorted(os.listdir(TEAMS))) if os.path.isdir(TEAMS) else '—'})")
    return open_pane(team) if argv[:1] == ["open"] else view(team)


if __name__ == "__main__":
    main(sys.argv[1:])
