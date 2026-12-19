#!/usr/bin/env python3
"""Live, animated graph of one Herdr agent team: who sends what to whom, inside the team and to other teams.

  agent-graph.py [--team NAME]       view (q quit · ↑↓ pick a message · Enter read it whole · Esc back)
  agent-graph.py open [--team NAME]  split the calling pane to the right and start the view there
  agent-graph.py log SENDER          hook side: Claude Code PreToolUse JSON on stdin -> team message log
  agent-graph.py statusline          Claude Code statusLine of a teammate: branch and context use -> state file,
                                     sidebar tokens $branch and $ctx, and the status line itself
  agent-graph.py selftest

A team is ~/.local/state/herdr-team/<team>/ (written by herdr-team): <agent>.md per teammate, team.tsv in team order,
lead first. Only messages between agents that are in herdr-teams are logged, to
~/.local/state/herdr-agent-graph/team-<team>.jsonl, by agent-graph.sh; a message across two teams goes to both logs.
"""
import glob
import json
import math
import os
import re
import select
import shlex
import shutil
import signal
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
GUEST_TTL = 3600  # another team leaves the graph after an hour without messages; its messages stay in the feed
TOKENS = ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")
TEXT, SUB, DIM, FAINT, WHITE = (205, 214, 244), (166, 173, 200), (127, 132, 156), (69, 71, 90), (245, 245, 250)
PALETTE = [(203, 166, 247), (148, 226, 213), (137, 180, 250), (250, 179, 135),
           (245, 194, 231), (249, 226, 175), (166, 227, 161), (116, 199, 236)]
STATUS = {  # icon (None = spinner), label, colour
    "working": (None, "working", (249, 226, 175)),
    "blocked": ("⚠", "needs input", (243, 139, 168)),
    "done": ("✓", "done", (166, 227, 161)),
    "idle": ("○", "idle", (127, 132, 156)),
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


def log_path(team):
    return os.path.join(LOGS, f"team-{team}.jsonl")


OPS = {";", "&", "&&", "|", "||", "(", ")", ";;", "|&"}
VALUED = {"--timeout", "--until"}
PREFIX = re.compile(r"^\s*\[from [^\]]*\]\s*")


def prompts(command):
    """(target, text) of every `herdr agent prompt TARGET TEXT` in a shell command."""
    try:
        lex = shlex.shlex(command, posix=True, punctuation_chars=";&|()")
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
            found.append((pos[0], PREFIX.sub("", pos[1]).strip()))
    return found


def log_hook(sender, hook):
    """Append the messages of one PreToolUse(Bash) call between agents of herdr-teams, to the log of each team
    involved. Logs the attempt: delivery is not known yet."""
    mine = team_of(sender)
    if not mine or not isinstance(hook, dict):
        return
    command = (hook.get("tool_input") or {}).get("command") or ""
    by_team = {}
    for to, text in prompts(command):
        theirs = team_of(to)
        if to == sender or not theirs:
            continue
        line = json.dumps({"ts": round(time.time(), 3), "from": sender, "to": to, "from_team": mine,
                           "to_team": theirs, "text": text[:4000]}, ensure_ascii=False)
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


def git_branch(cwd):
    """Current branch of the repository at cwd, "@sha" when detached, None outside git."""
    def git(*args):
        try:
            done = subprocess.run(["git", "-C", cwd, *args], capture_output=True, text=True, timeout=3)
        except (OSError, subprocess.SubprocessError):
            return ""
        return done.stdout.strip() if done.returncode == 0 else ""
    if not cwd:
        return None
    branch = git("rev-parse", "--abbrev-ref", "HEAD")
    if branch == "HEAD":
        return "@" + git("rev-parse", "--short", "HEAD")
    return branch or None


def ctx_icon(pct):
    return "○◔◑◕●"[sum(pct >= p for p in (20, 45, 70, 90))]


def statusline(data):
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
    model_id = (data.get("model") or {}).get("id") or ""
    if model_id and size and windows().get(model_id) != size:
        os.makedirs(LOGS, exist_ok=True)
        with open(WINDOWS, "w", encoding="utf-8") as f:
            json.dump({**windows(), model_id: size}, f)
    model = (data.get("model") or {}).get("display_name") or ""
    print(" · ".join(x for x in (f"⎇ {status['branch']}" if status["branch"] else "", ctx, model) if x))


def transcript_tokens(session_id):
    """(context size, model) of the latest request in a Claude Code transcript; the fallback until the statusLine runs."""
    hits = glob.glob(os.path.join(os.path.expanduser("~/.claude/projects"), "*", glob.escape(session_id) + ".jsonl"))
    if not session_id or not hits:
        return None
    try:
        with open(hits[0], "rb") as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - 262144))
            lines = f.read().split(b"\n")
    except OSError:
        return None
    for line in reversed(lines):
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


class Feed:
    """Tail of the team log, read by byte offset."""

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


class Agents(threading.Thread):
    """Live agent states, polled off the frame loop (one herdr call takes a few hundred ms)."""

    def __init__(self):
        super().__init__(daemon=True)
        self.by_name, self.status, self.slow = {}, {}, {}

    def run(self):
        tick = 0
        while True:
            try:
                out = subprocess.run([HERDR, "agent", "list"], capture_output=True, text=True, timeout=5).stdout
                self.by_name = {a["name"]: a for a in json.loads(out)["result"]["agents"] if a.get("name")}
            except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
                pass
            self.status = {n: self.read_status(n, a, tick % 4 == 0) for n, a in self.by_name.items()}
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

    def box(self, x, y, bw, bh, border, dashed=False):
        h, v = ("┄", "┆") if dashed else ("─", "│")
        self.put(x, y, "╭" + h * (bw - 2) + "╮", border)
        for r in range(1, bh - 1):
            self.put(x, y + r, v + " " * (bw - 2) + v, border)
        self.put(x, y + bh - 1, "╰" + h * (bw - 2) + "╯", border)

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
        self.feed = Feed(log_path(team))
        for e in self.feed.poll():  # history: shown in the feed, no packets
            self.place(e)
        self.agents = Agents()
        if poll_agents:
            self.agents.start()
        self.packets, self.sel, self.top, self.modal, self.mscroll = [], None, 0, False, 0

    # input
    def key(self, k):
        ev = self.feed.events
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
        if k == "UP" and ev:
            self.sel = len(ev) - 1 if self.sel is None else max(0, self.sel - 1)
        elif k == "DOWN" and self.sel is not None:
            self.sel = None if self.sel >= len(ev) - 1 else self.sel + 1
        elif k in ("\r", "\n") and ev:
            self.modal, self.mscroll = True, 0
        elif k == "\x1b":
            self.sel = None
        return True

    # state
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

    def tick(self, now):
        before = len(self.feed.events)
        new = self.feed.poll()
        for e in new:
            e["_seen"] = now
            self.place(e)
            a, b = self.node[e["from"]], self.node[e["to"]]
            if a != b:
                self.packets.append({"a": a, "b": b, "t0": now, "text": clean(e["text"])})
        if self.sel is not None:  # keep the picked message picked when old ones are trimmed
            self.sel = max(0, self.sel - (before + len(new) - len(self.feed.events)))
        self.packets = [p for p in self.packets if now - p["t0"] < max(LABEL_S, FLY + FLASH_S)]

    def layout(self, w, gy0, gy1, now):
        bh, lw = 6, min(32, w - 2)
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
        graph_h = min(h - 7, max(14, h // 2))
        gy0, gy1 = 2, 2 + graph_h
        boxes = self.layout(w, gy0, gy1, now)
        center = {n: ((x + bw / 2) * 2, (y + bh / 2) * 4) for n, (x, y, bw, bh) in boxes.items()}
        ev = self.feed.events

        self.draw_header(cv, w, now)

        # edges: lead to every teammate, plus any pair of nodes that has talked
        lead = self.names[0]
        talks = {}
        for e in ev:
            a, b = self.node.get(e["from"]), self.node.get(e["to"])
            if a in boxes and b in boxes and a != b:
                talks.setdefault(tuple(sorted((a, b))), []).append(e)
        pairs = {tuple(sorted((lead, n))) for n in self.names[1:]} | set(talks)
        spans = {}
        for a, b in pairs:
            u0, u1 = spans[(a, b)] = span(center[a], center[b], boxes[a], boxes[b])
            talk = talks.get((a, b), [])
            heat = sum(math.exp(-(now - e["ts"]) / 120) for e in talk[-50:])
            p0, p1 = center[a], center[b]
            steps = int(math.dist(p0, p1) * (u1 - u0)) + 1
            if not talk:
                for s in range(0, steps, 3):  # dotted: nobody has used this link yet
                    cv.dot(*lerp(p0, p1, u0 + (u1 - u0) * s / steps), FAINT)
                continue
            col = mix(mix(FAINT, self.color[self.node[talk[-1]["from"]]], 0.45), WHITE, min(0.5, heat * 0.25))
            for s in range(steps + 1):
                cv.dot(*lerp(p0, p1, u0 + (u1 - u0) * s / steps), col)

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
            (self.draw_guest if n.startswith("@") else self.draw_node)(cv, n, b, now)
        for (px, py), c, t in heads:
            cv.put(int(px // 2), int(py // 4), "●", mix(c, WHITE, 0.5 + 0.5 * math.sin(t * 20)), True)

        self.draw_feed(cv, w, gy1 + 1, h, now)
        if self.modal:
            self.draw_modal(cv, w, h)
        return cv.frame()

    def draw_header(self, cv, w, now):
        cv.put(1, 0, "◆", mix(self.color[self.names[0]], WHITE, 0.3 + 0.3 * math.sin(now * 2)), True)
        cv.put(3, 0, f"herdr · {self.team}", TEXT, True)
        hour = sum(1 for e in self.feed.events if now - e["ts"] < 3600)
        info = f"{hour} in the last hour  {datetime.fromtimestamp(now):%H:%M:%S}"
        cv.put(w - len(info) - 1, 0, info, DIM)

    def draw_node(self, cv, name, box, now):
        x, y, bw, bh = box
        a = self.agents.by_name.get(name)
        st = "offline" if not a else (a.get("agent_status") or "unknown")
        icon, label, scol = STATUS.get(st, STATUS["unknown"])
        c = self.color[name]
        if st == "working":
            icon = SPIN[int(now * 12) % len(SPIN)]
            border = mix(c, WHITE, 0.25 + 0.25 * math.sin(now * 5))
        elif st == "blocked":
            border = scol if int(now * 2.5) % 2 else mix(scol, FAINT, 0.6)
        elif st == "offline":
            border = FAINT
        else:
            border = mix(c, FAINT, 0.45)
        border = mix(border, WHITE, self.flash(name, now))
        cv.box(x, y, bw, bh, border, dashed=st == "offline")
        inner = bw - 4
        right = f"{label} {icon}" if inner >= len(name) + len(label) + 3 else icon
        cv.put(x + 2, y + 1, cut(name, inner - len(right) - 1), c, True)
        cv.put(x + bw - 2 - len(right), y + 1, right, scol)
        title = clean((a or {}).get("terminal_title_stripped") or "")
        cv.put(x + 2, y + 2, cut(title, inner), SUB)
        sub = clean(((a or {}).get("tokens") or {}).get("subagents") or "")
        self.draw_branch(cv, x + 2, y + 3, inner, name if a else None, sub)
        sent = sum(1 for e in self.feed.events if e["from"] == name)
        got = sum(1 for e in self.feed.events if e["to"] == name)
        self.draw_ctx(cv, x + 2, y + 4, inner, name if a else None, f"⇡{sent} ⇣{got}")

    def draw_branch(self, cv, x, y, width, name, extra=""):
        branch = (self.agents.status.get(name) or {}).get("branch") if name else None
        text = f"⎇ {branch}" if branch else ("⎇ no git" if name in self.agents.status else "")
        cv.put(x, y, cut(text, width), (166, 227, 161) if branch else DIM)
        if extra and len(text) + 2 + len(extra) <= width:
            cv.put(x + width - len(extra), y, extra, DIM)

    def draw_ctx(self, cv, x, y, width, name, extra=""):
        """Context use: a bar with the percent from the statusLine, else the token count from the transcript."""
        st = (self.agents.status.get(name) or {}) if name else {}
        tail = f"  {extra}" if extra else ""
        if st.get("ctx") is not None:
            pct = max(0, min(100, st["ctx"]))
            col = (166, 227, 161) if pct < 50 else (249, 226, 175) if pct < 75 else (250, 179, 135) if pct < 90 else (243, 139, 168)
            label = f" {'≈' if st.get('estimate') else ''}{pct}%"
            bar_w = max(3, min(10, width - len(label) - len(tail)))
            full = round(bar_w * pct / 100)
            cv.put(x, y, "▰" * full, col)
            cv.put(x + full, y, "▱" * (bar_w - full), FAINT)
            cv.put(x + bar_w, y, label, col, True)
        elif st.get("tokens"):
            cv.put(x, y, cut(f"context ≈{round(st['tokens'] / 1000)}k", width - len(tail)), SUB)
        else:
            cv.put(x, y, cut("context —" if name else "", width - len(tail)), DIM)
        if tail and width > len(tail) + 8:
            cv.put(x + width - len(extra), y, extra, DIM)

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
        sent = sum(1 for e in self.feed.events if self.node.get(e["from"]) == key)
        got = sum(1 for e in self.feed.events if self.node.get(e["to"]) == key)
        self.draw_ctx(cv, x + 2, y + 4, inner, first, f"⇡{sent} ⇣{got}")

    def draw_feed(self, cv, w, fy, h, now):
        title, hint = " messages ", " ↑↓ · Enter · q "
        cv.put(0, fy, "──" + title + "─" * max(0, w - len(title) - len(hint) - 2) + hint, FAINT)
        cv.put(2, fy, title, SUB, True)
        rows, ev = h - fy - 1, self.feed.events
        if rows <= 0:
            return
        if not ev:
            cv.put(2, fy + 1, "all quiet: team messages will show up here", DIM)
            return
        per = 2 if w < 70 else 1  # narrow pane: the text goes on its own line
        cap = max(1, rows // per)
        if self.sel is None:
            self.top = max(0, len(ev) - cap)
        else:
            self.sel = min(self.sel, len(ev) - 1)
            self.top = min(max(self.top, self.sel - cap + 1), self.sel)
        nw = min(16, max(len(n) for n in self.node))
        for r, e in enumerate(ev[self.top:self.top + cap]):
            yy, picked = fy + 1 + r * per, self.top + r == self.sel
            cf, ct = self.color.get(e["from"], SUB), self.color.get(e["to"], SUB)
            age = now - e.get("_seen", 0)
            cv.put(0, yy, "›" if picked else " ", WHITE, True)
            cv.put(2, yy, datetime.fromtimestamp(e["ts"]).strftime("%H:%M:%S"), TEXT if picked else DIM)
            x = 12
            cv.put(x, yy, cut(e["from"], nw).rjust(nw), cf, True)
            cv.put(x + nw + 1, yy, "━▶", mix(cf, ct, 0.5))
            cv.put(x + nw + 4, yy, cut(e["to"], nw).ljust(nw), ct, True)
            x += 2 * nw + 6
            if per == 2:
                x, yy = 4, yy + 1
            shown = cut(clean(e["text"]), w - x - 1)
            if age < TYPE_S:
                shown = shown[:int(len(shown) * age / TYPE_S)] + "▌"
            cv.put(x, yy, shown, TEXT if picked or age < 8 else SUB, picked)

    def draw_modal(self, cv, w, h):
        ev = self.feed.events
        if not ev:
            self.modal = False
            return
        e = ev[self.sel if self.sel is not None else -1]
        mw = max(20, min(w - 4, 100))
        inner = mw - 4
        lines = []
        for para in str(e["text"]).splitlines() or [""]:
            lines += [clean(s, keep_spaces=True) for s in textwrap.wrap(para, inner)] or [""]
        mh = max(6, min(h - 2, len(lines) + 5))
        room = mh - 5
        self.mscroll = min(self.mscroll, max(0, len(lines) - room))
        x0, y0 = (w - mw) // 2, (h - mh) // 2
        cf, ct = self.color.get(e["from"], SUB), self.color.get(e["to"], SUB)
        cv.box(x0, y0, mw, mh, cf)
        cv.put(x0 + 2, y0 + 1, e["from"], cf, True)
        cv.put(x0 + 3 + len(e["from"]), y0 + 1, "━▶", mix(cf, ct, 0.5))
        cv.put(x0 + 6 + len(e["from"]), y0 + 1, e["to"], ct, True)
        stamp = datetime.fromtimestamp(e["ts"]).strftime("%d.%m %H:%M:%S")
        cv.put(x0 + mw - 2 - len(stamp), y0 + 1, stamp, DIM)
        for r, line in enumerate(lines[self.mscroll:self.mscroll + room]):
            cv.put(x0 + 2, y0 + 3 + r, line, TEXT)
        more = len(lines) - self.mscroll - room
        cv.put(x0 + 2, y0 + mh - 2, (f"↓ {more} more lines · " if more > 0 else "") + "Esc to close", DIM)


# ── terminal ──────────────────────────────────────────────────────────────────────────────────────────

def keys(data):
    data = data.replace("\x1b[A", "\0U").replace("\x1bOA", "\0U").replace("\x1b[B", "\0D").replace("\x1bOB", "\0D")
    out, i = [], 0
    while i < len(data):
        if data[i] == "\0":
            out.append("UP" if data[i + 1] == "U" else "DOWN")
            i += 2
        else:
            out.append(data[i])
            i += 1
    return out


def view(team):
    import termios
    import tty
    v = View(team)
    fd = sys.stdin.fileno() if sys.stdin.isatty() else None
    old = termios.tcgetattr(fd) if fd is not None else None
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    sys.stdout.write("\x1b[?1049h\x1b[?25l")
    size, running = None, True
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
                for k in keys(os.read(fd, 64).decode("utf-8", "ignore")):
                    running = v.key(k) and running
    except KeyboardInterrupt:
        pass
    finally:
        if old is not None:
            termios.tcsetattr(fd, termios.TCSADRAIN, old)
        sys.stdout.write("\x1b[0m\x1b[?25h\x1b[?1049l")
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
    assert prompts(cmd) == [("search-web", "it's ok; (really)"), ("search-api", "two\nlines")], prompts(cmd)
    assert prompts("herdr agent wait search-web --until idle; herdr pane run w1:p2 'ls'") == []
    assert prompts("echo 'herdr agent prompt x y'") == []
    assert prompts("herdr agent prompt 'unterminated") == []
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
        with open(WINDOWS, "w") as f:
            json.dump({"claude-opus-5-5[1m]": 1000000}, f)
        assert window_of("claude-opus-5-5") == 1000000 and window_of("claude-haiku-5-5") is None
        v.agents.status["t-a"] = {"branch": "main", "ctx": 27, "estimate": True, "tokens": 266000}
        assert v.render(80, 40, time.time())
    print("ok")


def main(argv):
    if argv[:1] == ["selftest"]:
        return selftest()
    if argv[:1] == ["statusline"]:
        try:
            return statusline(json.load(sys.stdin))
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
