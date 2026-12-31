#!/usr/bin/env python3
"""Gives the agents of a Herdr team their tasks by the clock, or when there are new commits in a project.

  team-schedule.py start TEAM   start the background process of the team, if it has a schedule and none is running
  team-schedule.py show TEAM    the tasks of the schedule, when each was last given and what is wrong with the file
  team-schedule.py run TEAM     the background process itself

The schedule is TEAM.schedule.txt next to the team file (herdr-team notes where in <team>/schedule.path), else in the
lead's folder. One task per line, AGENT WHEN TASK, # starts a comment:

  web     daily 09:00     Run npm audit and fix what is safe to fix
  api     mon-fri 18:00   Run all the tests, find out why the failed ones fail
  worker  every 2h        Look for new errors in logs/worker.log
  web     commit api      Check that the frontend still calls the API the way it works now

The file is read again on every step, so edits work at once. A task waits until its agent is free and the user is not
writing to it in its pane; however often it came due meanwhile, it is given once. "commit api": new commits, pulls and
merges on any branch of api's project, whoever made them, once the agent api is not working any more. The process ends when
the file is gone or no agent of the team has run for five minutes.
"""
import fcntl
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timedelta

BASE = os.environ.get("XDG_STATE_HOME") or os.path.expanduser("~/.local/state")
TEAMS = os.path.join(BASE, "herdr-team")
HERDR = os.environ.get("HERDR_BIN_PATH") or "herdr"
GRAPH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "agent-graph.py")
STEP_S = float(os.environ.get("HERDR_TEAM_SCHEDULE_STEP") or 10)
GONE_S = 300  # the team is closed: none of its agents has run for this long
TRIES = 5  # a task that Herdr refuses to send this many times in a row waits for its next time
PER_HOUR = 6  # a "commit" task is given at most this often: agents whose commits set each other off must not eat the limits
DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]


# ── the schedule file ─────────────────────────────────────────────────────────────────────────────────

def team_members(team):
    """[(agent, path)], lead first."""
    with open(os.path.join(TEAMS, team, "team.tsv"), encoding="utf-8") as f:
        return [tuple(line.split("\t")[:2]) for line in f if line.count("\t")]


def schedule_path(team):
    try:
        with open(os.path.join(TEAMS, team, "schedule.path"), encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return os.path.join(team_members(team)[0][1], f"{team}.schedule.txt")


def parse_when(kind, value, names):
    """(what to check, its value), or ValueError with what is wrong."""
    if kind == "every":
        m = re.fullmatch(r"(\d+)([mh])", value)
        seconds = int(m[1]) * {"m": 60, "h": 3600}[m[2]] if m else 0
        if seconds < 300:
            raise ValueError(f'"every {value}": write it like 30m or 2h, 5m at least')
        return "every", seconds
    if kind == "commit":
        if value not in names:
            raise ValueError(f'"commit {value}": no such agent in the team')
        return "commit", value
    days = set()
    for part in (["mon-sun"] if kind == "daily" else kind.split(",")):
        ends = part.split("-")
        if len(ends) > 2 or any(d not in DAYS for d in ends):
            raise ValueError(f'"{kind} {value}": use every 2h, daily 09:00, mon-fri 09:00, mon,thu 09:00 or commit AGENT')
        a, b = DAYS.index(ends[0]), DAYS.index(ends[-1])
        days |= {(a + i) % 7 for i in range((b - a) % 7 + 1)}
    m = re.fullmatch(r"(\d\d?):(\d\d)", value)
    if not m or int(m[1]) > 23 or int(m[2]) > 59:
        raise ValueError(f'"{kind} {value}": the time is written like 09:00')
    return "clock", (days, int(m[1]), int(m[2]))


def parse(text, names):
    """(tasks, errors) of a schedule. A bad line is an error, the other lines still work."""
    tasks, errors = [], []
    for n, line in enumerate(text.splitlines(), 1):
        if not line.strip() or line.strip().startswith("#"):
            continue
        parts = line.split(None, 3)
        try:
            if len(parts) < 4:
                raise ValueError("write AGENT WHEN TASK, e.g. web daily 09:00 Run npm audit")
            agent, kind, value, task = parts
            if agent not in names:
                raise ValueError(f'no agent "{agent}" in the team')
            kind = kind.lower()
            how, arg = parse_when(kind, value, names)
            if how == "commit" and leads_to(tasks, agent, arg):
                raise ValueError(f'"{agent} commit {arg}" closes a circle: their commits would set each other off forever')
        except ValueError as e:
            errors.append(f"line {n}: {e}")
            continue
        when = f"{kind} {value}"
        tasks.append({"id": f"{agent} {when} {task.strip()}", "agent": agent, "when": when, "how": how, "arg": arg,
                      "task": task.strip()})
    return tasks, errors


def leads_to(tasks, a, b):
    """Do commits of a set off b, through the "commit" tasks there are?"""
    seen, todo = set(), [a]
    while todo:
        x = todo.pop()
        if x == b:
            return True
        if x not in seen:
            seen.add(x)
            todo += [t["agent"] for t in tasks if t["how"] == "commit" and t["arg"] == x]
    return False


def load(team):
    """(tasks, errors), or None if there is no schedule."""
    try:
        with open(schedule_path(team), encoding="utf-8", errors="replace") as f:
            return parse(f.read(), [name for name, _ in team_members(team)])
    except FileNotFoundError:
        return None


# ── what is due ───────────────────────────────────────────────────────────────────────────────────────

def git(folder, *args):
    try:
        return subprocess.run(["git", "-C", folder, *args], capture_output=True, text=True, errors="replace", timeout=20).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def commits(folder, since):
    """(what was committed, pulled or merged after `since` and changes something in this folder, the time up to which it has
    looked). The repository may hold other projects too. The branches' reflogs know all of it, also what was done in other
    worktrees."""
    out = git(folder, "log", "-g", "--branches", "--date=unix", "--format=%gd%x09%H%x09%gs")
    entries = [m.groups() for m in (re.match(r"(.*)@\{(\d+)\}\t(\w+)\t(.*)", line) for line in out.splitlines()) if m]
    found, upto = [], since
    for i, (ref, ts, new, what) in enumerate(entries):
        if int(ts) <= since or not re.match(r"(commit|pull|merge|cherry-pick|revert|am)\b", what):
            continue
        upto = max(upto, int(ts))
        old = next((e[2] for e in entries[i + 1:] if e[0] == ref), None)  # where the branch was before; None: its first commit
        if old and not git(folder, "diff", "--name-only", old, new, "--", "."):
            continue
        span = f"{old[:9]}..{new[:9]}" if old and re.match("pull|merge", what) else new[:9]
        found.append((int(ts), f"{span} {re.sub('^(refs/)?heads/', '', ref)}: {what}"))
    return [text for _, text in sorted(found)], upto


def slot(days, hour, minute, day):
    """Timestamp of the time on this day, None if it is not one of the days."""
    return day.replace(hour=hour, minute=minute, second=0, microsecond=0).timestamp() if day.weekday() in days else None


def due(task, seen, now, folders, busy):
    """(is it due, what is new in the repository, the moment up to which there is nothing more to look at)."""
    last = seen["last"]
    if task["how"] == "commit":
        if task["arg"] in busy or len([t for t in seen["given"] if now - t < 3600]) >= PER_HOUR:
            return False, [], last
        new, upto = commits(folders[task["arg"]], last)
        return bool(new), new, upto
    if task["how"] == "every":
        is_due = now - last >= task["arg"]
    else:  # missed while the computer slept or the agent was busy: given later the same day
        at = slot(*task["arg"], datetime.fromtimestamp(now))
        is_due = bool(at and last < at <= now)
    return is_due, [], now if is_due else last


def upcoming(task, seen, now, folders):
    if due(task, seen, now, folders, set())[0]:
        return f"as soon as {task['agent']} is free" + (f" and {task['arg']} is not working" if task["how"] == "commit" else "")
    if task["how"] == "commit":
        return f"when there are new commits in {task['arg']}"
    if task["how"] == "every":
        at = seen["last"] + task["arg"]
    else:
        days = (datetime.fromtimestamp(now) + timedelta(days=d) for d in range(8))
        at = next(at for at in (slot(*task["arg"], day) for day in days) if at and at > now)
    return datetime.fromtimestamp(at).strftime("%a %H:%M")


def message(task, new, path):
    when = f"new commits in {task['arg']}" if task["how"] == "commit" else task["when"]
    text = f"[scheduled task, {when}] {task['task']}\n"
    if new:
        text += f"\nNew in the repository of \"{task['arg']}\":\n" + "\n".join(new[-20:]) + "\n"
    return text + (f"\nThe user has set up this task in advance, in {path}. Nobody waits for a reply to this message. Do the "
                   "task by the team rules and record it in the team journal when it is finished, but not while you still wait "
                   "for something in other work: recording may clear your session. If it turns out that there is nothing to do, "
                   "say so and end your turn without a journal entry.")


# ── the background process ────────────────────────────────────────────────────────────────────────────

def state_path(team):
    return os.path.join(TEAMS, team, "schedule.json")


def read_state(team):
    try:
        with open(state_path(team), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def write_state(team, state):
    tmp = state_path(team) + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False)
    os.replace(tmp, state_path(team))


def statuses():
    """{agent: status} of the running agents, None if Herdr does not answer."""
    try:
        out = subprocess.run([HERDR, "agent", "list"], capture_output=True, text=True, timeout=20).stdout
        return {a["name"]: a.get("agent_status") for a in json.loads(out)["result"]["agents"] if a.get("name")}
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        return None


def give(agent, text):
    """Sends the task to the agent. Returns what went wrong, None if it is sent."""
    try:
        done = subprocess.run([HERDR, "agent", "prompt", agent, text], capture_output=True, text=True, timeout=60)
    except subprocess.TimeoutExpired:  # it may have arrived all the same: better lost than given over and over
        log(f"{agent}: Herdr did not answer, the task may not have arrived")
        return None
    except OSError as e:
        return str(e)
    out = (done.stderr + done.stdout).strip()
    return None if done.returncode == 0 and "agent_blocked" not in out else out or "Herdr could not do it"


def typing(agent):
    """The user has started a message in the agent's input box, so a task typed there now would be added to it, or Claude Code
    asks the user something, and it would be the answer. The team graph next to this file can tell."""
    try:
        return subprocess.run([sys.executable, GRAPH, "typing", agent], capture_output=True, text=True,
                              stdin=subprocess.DEVNULL, timeout=30).stdout.strip() in ("typing", "question")
    except (OSError, subprocess.SubprocessError):
        return False


def limited(team, agent, now):
    """A usage limit has ended the agent's turn, and it is not over yet (written by agent-graph.py, limit_hook): a task given
    now would only hit it again."""
    try:
        with open(os.path.join(TEAMS, team, f"{agent}.limit.json"), encoding="utf-8") as f:
            return now < json.load(f)["until"] + 300
    except (OSError, ValueError, KeyError, TypeError):
        return False


def log(text):
    try:
        print(datetime.now().strftime("%Y-%m-%d %H:%M:%S"), text, flush=True)
    except OSError:  # the disk is full
        pass


def step(team, tasks, state, free, busy, now):
    """Gives what is due to the agents that are free, one task per agent. The state is saved first and then changed, so what
    can't be noted is not given."""
    def note(task, **news):
        fresh = {**state, task["id"]: {**state[task["id"]], **news}}
        write_state(team, fresh)
        state.update(fresh)

    # a line that is new or has been changed starts counting from now
    lines = {t["id"]: state.get(t["id"]) or {"last": now, "given": []} for t in tasks}
    if lines != state:
        write_state(team, lines)
        state.clear()
        state.update(lines)
    free, folders = set(free), dict(team_members(team))
    for t in tasks:
        if t["agent"] not in free:
            continue
        seen = state[t["id"]]
        is_due, new, upto = due(t, seen, now, folders, busy)
        if not is_due:
            if upto > seen["last"]:  # there are commits, but not in this project
                note(t, last=upto)
            continue
        if limited(team, t["agent"], now) or typing(t["agent"]):  # it waits as for a busy agent: not a failed try
            continue
        free.discard(t["agent"])
        # noted before it is sent: after a crash in between a task is lost, not given over and over
        note(t, last=upto, given=[x for x in seen["given"] if now - x < 3600] + [now], at=now, tried=0)
        wrong = give(t["agent"], message(t, new, schedule_path(team)))
        if wrong:
            tried = seen.get("tried", 0) + 1
            again = tried < TRIES
            note(t, last=seen["last"] if again else upto, given=seen["given"], at=seen.get("at"), tried=tried if again else 0)
            wrong = f": not sent, {'will try again' if again else 'left until its next time'}: {wrong[:200]}"
        log(f"{t['agent']}: {t['when']}: {t['task'][:80]}{wrong or ''}")


def lock(team):
    """The open lock file, None if the team's process is already running."""
    f = open(os.path.join(TEAMS, team, "schedule.lock"), "a")
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return f
    except OSError:
        f.close()
        return None


def run(team):
    held = lock(team)
    if not held:
        return
    log("started")
    # the monotonic clock stands still while the computer sleeps: a night's sleep is not a closed team
    state, was_free, alive, told = read_state(team), set(), time.monotonic(), []
    while True:
        try:
            loaded = load(team)
            if loaded is None:  # an editor that saves the file may have moved the old one away for a moment
                time.sleep(1)
                loaded = load(team)
            if loaded is None:
                log("the schedule is gone, stopped")
                return
            tasks, wrong = loaded
            names = {n for n, _ in team_members(team)}
            running = {n: s for n, s in (statuses() or {}).items() if n in names}
            if running:
                alive = time.monotonic()
            elif time.monotonic() - alive > GONE_S:
                log("the team is not running, stopped")
                return
            # free for two steps in a row: a session that has just finished its task is cleared a moment later
            is_free = {n for n, s in running.items() if s in ("idle", "done")}
            free, was_free = is_free & was_free, is_free
            step(team, tasks, state, free, set(running) - is_free, time.time())
        except OSError as e:  # say, the disk is full: the next step tries again
            wrong = [f"nothing can be given now: {e}"]
        if wrong != told:
            for e in wrong:
                log(e)
            told = wrong
        time.sleep(STEP_S)


def start(team):
    loaded = load(team)
    if loaded is None:
        return
    for e in loaded[1]:
        print(f"{schedule_path(team)}: {e}")
    with open(os.path.join(TEAMS, team, "schedule.log"), "a") as out:
        subprocess.Popen([sys.executable, os.path.abspath(__file__), "run", team], stdin=subprocess.DEVNULL, stdout=out,
                         stderr=out, cwd="/", start_new_session=True)


def show(team):
    path, loaded = schedule_path(team), load(team)
    if loaded is None:
        print(f"No schedule yet. Write it to {path}, one task per line, e.g.\n"
              f"{team_members(team)[0][0]}  daily 09:00  Run npm audit and fix what is safe to fix")
        return
    tasks, errors = loaded
    state, now, folders = read_state(team), time.time(), dict(team_members(team))
    print(path)
    for t in tasks:
        seen = state.get(t["id"]) or {"last": now, "given": []}
        last = datetime.fromtimestamp(seen["at"]).strftime("%Y-%m-%d %H:%M") if seen.get("at") else "never"
        print(f"\n{t['agent']} · {t['when']} · last: {last} · next: {upcoming(t, seen, now, folders)}\n{t['task']}")
    for e in errors:
        print(f"\n⚠ {e}")
    log_path = os.path.join(TEAMS, team, "schedule.log")
    if os.path.exists(log_path):
        print(f"\nWhat was given and when: {log_path}")
    held = lock(team)
    if held:
        held.close()
        running = set(statuses() or {}) & set(folders)
        if running:
            start(team)
        print("\nThe schedule " + ("was not being watched, started it." if running else "is not working now: the team is not running."))


def main(argv):
    if len(argv) != 2 or argv[0] not in ("start", "run", "show"):
        sys.exit(__doc__)
    if not os.path.isfile(os.path.join(TEAMS, argv[1], "team.tsv")):
        sys.exit(f"herdr-team: no such team: {argv[1]}")
    {"start": start, "run": run, "show": show}[argv[0]](argv[1])


if __name__ == "__main__":
    main(sys.argv[1:])
