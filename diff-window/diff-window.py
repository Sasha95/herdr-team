#!/usr/bin/env python3
"""The changes of one agent in a Herdr popup: Hunk, plus what it lacks as a window: a ✕ in the corner and Esc to close.

Herdr runs it in the agent's folder (herdr-plugin.toml), the team graph asks for it on a click on the agent.
Hunk gets the theme that is set in Herdr, Herdr's own background, and notes for the changes: what the agent wrote about
them in the team journal (HERDR_TEAM_JOURNAL, HERDR_TEAM_AGENT).
HERDR_TEAM_DIFF is a shell command to run instead of Hunk; its $1 is what to compare with, e.g. HEAD.
"""
import fcntl
import json
import os
import pty
import re
import select
import shutil
import signal
import struct
import subprocess
import tempfile
import termios
import tty
from datetime import datetime

STRIP = 4  # columns on the right that the viewer does not get: the ✕ stands there
ESC = re.compile(rb"\x1b|\x1b\[27(;1(:1)?)?u")  # plain, and in the kitty keyboard protocol
MOUSE = re.compile(rb"\x1b\[<(\d+);(\d+);(\d+)[Mm]")
CROSS = "\x1b7\x1b[1;{}H\x1b[0;1;38;2;243;139;168m✕\x1b[0m\x1b8"
RESET = "\x1b[?1000l\x1b[?1002l\x1b[?1003l\x1b[?1006l\x1b[?2004l\x1b[0m\x1b[?25h\x1b[?1049l"
# Herdr theme -> the same one in Hunk: dark, light
THEMES = [("catppuccin", "catppuccin-mocha", "catppuccin-latte", "catppuccin-latte"),
          ("tokyo-night", "tokyo-night", "tokyo-night-day", "github-light-default"),  # Hunk has no light Tokyo Night
          ("gruvbox", "gruvbox-dark-medium", "gruvbox-light", "gruvbox-light-medium"),
          ("one-dark", "one-dark-pro", "one-light", "one-light"),
          ("solarized", "solarized-dark", "solarized-light", "solarized-light"),
          ("kanagawa", "kanagawa-wave", "kanagawa-lotus", "kanagawa-lotus"),
          ("rose-pine", "rose-pine", "rose-pine-dawn", "rose-pine-dawn"),
          ("dracula", "dracula", "", ""), ("nord", "nord", "", ""), ("vesper", "vesper", "", ""), ("terminal", "auto", "", "")]
ALIASES = {"catppuccin-mocha": "catppuccin", "latte": "catppuccin-latte", "light": "catppuccin-latte", "tokyonight": "tokyo-night",
           "tokyo-day": "tokyo-night-day", "tokyonight-day": "tokyo-night-day", "gruvbox-dark": "gruvbox", "onedark": "one-dark",
           "onelight": "one-light", "solarized-dark": "solarized", "lotus": "kanagawa-lotus", "rosepine": "rose-pine",
           "rosepine-dawn": "rose-pine-dawn", "dawn": "rose-pine-dawn"}


def light_terminal():
    """Is the background of the terminal light? Herdr answers for the terminal it runs in."""
    write(1, b"\x1b]11;?\x1b\\")
    answer = b""
    while not re.search(rb"(\x07|\x1b\\)$", answer) and select.select([0], [], [], 0.2)[0]:
        answer += os.read(0, 1024)
    rgb = re.search(rb"rgb:([0-9a-fA-F]{2})[0-9a-fA-F]*/([0-9a-fA-F]{2})[0-9a-fA-F]*/([0-9a-fA-F]{2})", answer)
    return bool(rgb) and sum(int(c, 16) * k for c, k in zip(rgb.groups(), (0.299, 0.587, 0.114))) > 128


def theme():
    """Hunk's name of the theme that is set in Herdr."""
    home = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    try:
        with open(os.environ.get("HERDR_CONFIG_PATH") or os.path.join(home, "herdr", "config.toml"), encoding="utf-8") as f:
            table = re.search(r"^\[theme\][^\n]*\n(.*?)(?=^\s*\[|\Z)", f.read(), re.S | re.M)
    except OSError:
        table = None
    conf = dict(re.findall(r"""^\s*(\w+)\s*=\s*["']?([^"'#\n]*?)["']?\s*(?:#.*)?$""", table[1], re.M)) if table else {}

    def known(name):
        name = re.sub("[ _]", "-", (name or "").lower())
        return ALIASES.get(name, name)
    name = known(conf.get("name")) or THEMES[0][0]
    row = next((t for t in THEMES if name in (t[0], t[2])), THEMES[0])
    if conf.get("auto_switch") == "true":
        light = light_terminal()
        name = known(conf.get("light_name" if light else "dark_name")) or (light and row[2]) or row[0]
    return next((hunk for t in THEMES for herdr, hunk in (t[:2], t[2:]) if herdr and herdr == name), THEMES[0][1])


def git(*args):
    done = subprocess.run(["git", *args], capture_output=True, encoding="utf-8", errors="replace")
    return done.stdout.strip() if done.returncode == 0 else ""


def compared():
    """The last commit while there are uncommitted changes; else the main branch: everything this branch has added to it."""
    head = git("rev-parse", "--verify", "-q", "HEAD")
    if head and not git("status", "--porcelain"):
        for main in (git("rev-parse", "--abbrev-ref", "origin/HEAD"), "origin/main", "origin/master", "main", "master"):
            fork = main and git("merge-base", "HEAD", main)
            if fork:
                return "HEAD" if fork == head else f"{main}...HEAD"
    return "HEAD" if head else ""


def first_lines(base, committed):
    """{changed file: where its first change is, as a range of Hunk's notes}, in the order of git, new files last."""
    top, found, path, old, skip = git("rev-parse", "--show-toplevel"), {}, "", "", 0
    what = ["diff-tree", "-r", base, "HEAD"] if committed else ["diff-index", base]  # unlike git diff, these leave the index alone
    diff = git("-c", "core.quotePath=false", what[0], "-p", "-U0", "-M", "--no-ext-diff", "--no-textconv", "--no-color",
               "--src-prefix=a/", "--dst-prefix=b/", *what[1:])
    for line in diff.split("\n"):
        hunk = re.match(r"@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@", line)
        if skip and line[:1] in "+-":
            skip -= 1
        elif line.startswith("--- "):
            old = line[6:].rstrip("\t")
        elif line.startswith("+++ "):
            path = old if line == "+++ /dev/null" else line[6:].rstrip("\t")
        elif hunk:
            a, b, c, d = (int(x or 1) for x in hunk.groups())
            skip = b + d
            found.setdefault(path, {"newRange": [c, c]} if d else {"oldRange": [a, a]})
    if not committed:
        for new in git("-C", top, "ls-files", "-o", "--exclude-standard", "-z").split("\0"):
            if new:
                found[new] = {"newRange": [1, 1]}
    return found


def notes(against):
    """What the agent wrote in the team journal about these changes, in the format of hunk --agent-context, or None. A line
    "path: text" goes to that file, the rest of the summary to the first one."""
    agent, fork = os.environ.get("HERDR_TEAM_AGENT"), against.split("...")[0]
    committed = fork != against
    base = git("merge-base", "HEAD", fork) if committed else "HEAD"
    since, branch = int(git("log", "-1", "--format=%ct", base) or 0), git("rev-parse", "--abbrev-ref", "HEAD")
    entries = []
    try:
        with open(os.environ.get("HERDR_TEAM_JOURNAL") or os.devnull, encoding="utf-8") as f:
            for line in f:
                e = json.loads(line)
                if (e["agent"] == agent and e["ts"] >= since and e.get("branch", "").rsplit("@", 1)[0] == branch
                        and (committed or e.get("dirty", True))):  # all was committed then: not about what is uncommitted now
                    entries.append(e)
    except (OSError, ValueError, KeyError, TypeError):
        pass
    files = first_lines(base, committed) if entries else {}
    if not files:
        return None
    general, by_file = [], {path: [] for path in files}
    for e in entries[-5:]:
        author, rest = f"{agent} · {datetime.fromtimestamp(e['ts']):%d.%m %H:%M}", []
        for line in str(e["text"]).strip().splitlines():
            m = re.match(r"\s*(?:[-*•]\s+)?`?([^\s`:]+)`?(?:\s*:|\s+[—–-])\s+(\S.*)", line)
            path = m and next((p for p in files if p == m[1] or p.endswith("/" + m[1])), None)
            if path:
                by_file[path].append({**files[path], "summary": m[2], "author": author})
            elif line.strip():
                rest.append(line.strip())
        if rest:
            general.append({"summary": rest[0], "rationale": "\n".join(rest[1:]), "author": author})
    first = next(iter(files))
    by_file[first] = [{**files[first], **n} for n in general] + by_file[first]
    return {"version": 1, "files": [{"path": p, "annotations": n} for p, n in by_file.items()]}


def viewer(tmp):
    """Command line of the diff viewer, None if there is none."""
    against = compared()
    if os.environ.get("HERDR_TEAM_DIFF"):
        return ["sh", "-c", os.environ["HERDR_TEAM_DIFF"], "sh", against]
    hunk = shutil.which("hunk")
    # no --watch: in a long session it takes more and more memory, and this window is a quick look
    if not hunk:
        return None
    argv = [hunk, "diff", *([against] if against else []), "--no-watch", "--sidebar", "--theme", theme(), "--transparent-bg"]
    about = notes(against) if against else None
    if about:
        with open(os.path.join(tmp, "notes.json"), "w", encoding="utf-8") as f:
            json.dump(about, f)
        argv += ["--agent-context", f.name, "--agent-notes"]
    return argv


def write(fd, data):
    while data:
        data = data[os.write(fd, data):]


def resize(fd, size):
    fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", size.lines, max(20, size.columns - STRIP), 0, 0))


def closes(data, columns):
    """Esc, or a click on the ✕."""
    return ESC.fullmatch(data) or any(b == b"0" and y == b"1" and int(x) > columns - STRIP for b, x, y in MOUSE.findall(data))


def say(text):
    """A message instead of the diff, until a key or a click."""
    write(1, ("\r\n  " + text.replace("\n", "\r\n  ") + "\r\n\r\n  Any key closes the window.").encode())
    os.read(0, 1024)


def show(argv):
    """Run the viewer in a terminal of its own, a bit narrower than the window, until it quits or the window is closed.
    Returns its exit status, None if the window was closed."""
    size = os.get_terminal_size()
    pid, fd = pty.fork()
    if pid == 0:
        try:
            resize(0, size)
            os.execvp(argv[0], argv)
        except OSError as e:
            print(e)
        os._exit(127)
    signal.signal(signal.SIGWINCH, lambda *_: resize(fd, os.get_terminal_size()))
    write(1, b"\x1b[?1000h\x1b[?1006h")
    mouse = drawn = False
    try:
        while True:
            ready = select.select([0, fd], [], [], None if drawn else 0.05)[0]
            if fd in ready:
                try:
                    out = os.read(fd, 65536)
                except OSError:  # Linux: the viewer has quit
                    out = b""
                if not out:
                    return os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1])
                mouse = mouse or re.search(rb"\x1b\[\?100[023]", out)
                drawn = False
                write(1, out)
            elif not ready:  # a pause in the output: not in the middle of an escape sequence
                drawn = True
                write(1, CROSS.format(os.get_terminal_size().columns - 1).encode())
            if 0 in ready:
                data = os.read(0, 4096)
                if data == b"\x1b" and select.select([0], [], [], 0.05)[0]:  # the start of a longer key sequence
                    data += os.read(0, 4096)
                if not data or closes(data, os.get_terminal_size().columns):
                    os.killpg(pid, signal.SIGTERM)
                    return None
                write(fd, data if mouse else MOUSE.sub(b"", data))
    finally:
        signal.signal(signal.SIGWINCH, signal.SIG_DFL)
        write(1, RESET.encode())


def main():
    os.environ["GIT_OPTIONAL_LOCKS"] = "0"  # the agent may be committing right now
    os.environ["HUNK_MCP_DISABLE"] = "1"  # no Hunk daemon: it would stay in memory after the window is closed
    old = termios.tcgetattr(0)
    tty.setraw(0)
    try:
        if not git("rev-parse", "--show-toplevel"):
            return say(f"No git repository in {os.getcwd()}")
        with tempfile.TemporaryDirectory() as tmp:
            argv = viewer(tmp)
            if not argv:
                return say("Hunk shows the changes here, and it is not installed:\n\n  brew install hunk\n  npm install -g hunkdiff")
            status = show(argv)
        if status:
            say(f"{os.path.basename(argv[0])} has quit with status {status}. If it is an old version of Hunk: hunk update")
    finally:
        termios.tcsetattr(0, termios.TCSADRAIN, old)


if __name__ == "__main__":
    main()
