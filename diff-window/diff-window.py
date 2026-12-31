#!/usr/bin/env python3
"""The changes of one agent in a Herdr popup: Hunk, plus what it lacks as a window: Esc to close,
and a bottom row that switches between the uncommitted changes and the commits of the branch.

Herdr runs it in the agent's folder (herdr-plugin.toml), the team graph asks for it on the key d.
Hunk gets the theme that is set in Herdr with Herdr's own background (its own look if none is set), and notes for the
changes: what the agent wrote about them in the team journal (HERDR_TEAM_JOURNAL, HERDR_TEAM_AGENT).
Hunk opens at the place where the window was closed (remember-place.mjs).
What the user writes next to the code in Hunk (comments.mjs) goes to the agent in one message when the window closes, by
HERDR_TEAM_SCRIPT --comments HERDR_TEAM HERDR_TEAM_AGENT. Without them, as in a pane of no team, there is nobody to send it to.
A click outside the popup cannot close it: Herdr drops such clicks and does not pass them on.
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
from functools import lru_cache

ESC = re.compile(rb"\x1b|\x1b\[27(;1(:1)?)?u")  # plain, and in the kitty keyboard protocol
SWITCH = re.compile(rb"\x14|\x1b\[(116|1077)(:\d*)*;5(:1)?u|\x1b\[27;5;116~")  # Ctrl+T, in a Russian layout too: 1077 is "е"
ENTER = re.compile(rb"\r|\n|\x1b\[13(;1(:1)?)?u")
DROP = re.compile(rb"[xX]|\xd1\x87|\x1b\[(120|1095)(:\d*)*(;1(:1)?)?u")  # x, in a Russian layout "ч"
# Hunk knows its keys in a Latin layout only: c and Ctrl+S are "с" and "ы" in a Russian one
COMMENT = re.compile(rb"\xd1\x81|\x1b\[1089(:\d*)*(;1(:1)?)?u")
SAVE = re.compile(rb"\x1b\[1099(:\d*)*;5(:1)?u")
MOUSE = re.compile(rb"\x1b\[<(\d+);(\d+);(\d+)[Mm]")
RESET = "\x1b[r\x1b[<u\x1b[?1000l\x1b[?1002l\x1b[?1003l\x1b[?1006l\x1b[?2004l\x1b[0m\x1b[?25h\x1b[?1049l"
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


@lru_cache
def theme():
    """Hunk's name of the theme that is set in Herdr, None if none is set: Hunk then looks as it does in a pane."""
    home = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    try:
        with open(os.environ.get("HERDR_CONFIG_PATH") or os.path.join(home, "herdr", "config.toml"), encoding="utf-8") as f:
            table = re.search(r"^\[theme\][^\n]*\n(.*?)(?=^\s*\[|\Z)", f.read(), re.S | re.M)
    except OSError:
        table = None
    conf = dict(re.findall(r"""^\s*(\w+)\s*=\s*["']?([^"'#\n]*?)["']?\s*(?:#.*)?$""", table[1], re.M)) if table else {}
    if not conf:
        return None

    def known(name):
        name = re.sub("[ _]", "-", (name or "").lower())
        return ALIASES.get(name, name)
    name = known(conf.get("name")) or THEMES[0][0]
    row = next((t for t in THEMES if name in (t[0], t[2])), THEMES[0])
    if conf.get("auto_switch") == "true":
        light = light_terminal()
        name = known(conf.get("light_name" if light else "dark_name")) or (light and row[2]) or row[0]
    return next((hunk for t in THEMES for herdr, hunk in (t[:2], t[2:]) if herdr and herdr == name), THEMES[0][1])


def git(*args, strip=True):
    done = subprocess.run(["git", *args], capture_output=True, encoding="utf-8", errors="replace")
    return (done.stdout.strip() if strip else done.stdout) if done.returncode == 0 else ""


def views():
    """What can be shown: [(what to compare with, its name)]: the uncommitted changes, if there are any, and the commits
    of the branch: what it has added to the main one."""
    head = git("rev-parse", "--verify", "-q", "HEAD")
    if not head:
        return [("", "no commits yet")]
    files, branch = len(git("status", "--porcelain", "-uall").splitlines()), []
    for main in (git("rev-parse", "--abbrev-ref", "origin/HEAD"), "origin/main", "origin/master", "main", "master"):
        fork = main and git("merge-base", "HEAD", main)
        if fork:
            if fork != head:
                n = git("rev-list", "--count", f"{fork}..HEAD")
                branch = [(f"{main}...HEAD", f"{n} commit{'s' * (n != '1')} since {main}")]
            break
    return ([("HEAD", f"uncommitted: {files} file{'s' * (files != 1)}")] if files or not branch else []) + branch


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


def recipient():
    """The agent the user's comments go to, None if this window belongs to no team or the viewer has no comments."""
    return not os.environ.get("HERDR_TEAM_DIFF") and all(os.environ.get(v) for v in ("HERDR_TEAM_SCRIPT", "HERDR_TEAM", "HERDR_TEAM_AGENT")) and os.environ["HERDR_TEAM_AGENT"] or None


def written(tmp):
    """What comments.mjs has written: (is a comment being written, the saved ones)."""
    if not recipient():
        return False, []
    try:
        with open(os.path.join(tmp, "comments.json"), encoding="utf-8") as f:
            found = json.load(f)
        return found["writing"], found["comments"]
    except (OSError, ValueError, KeyError):
        return False, []


def about_code(comment, against):
    """The lines of code a comment is about: their numbers change when the agent goes on."""
    fork = against.split("...")[0]
    committed = fork != against
    if comment["side"] == "old":
        text = git("show", f"{git('merge-base', 'HEAD', fork) if committed else 'HEAD'}:{comment['path']}", strip=False)
    elif committed:
        text = git("show", f"HEAD:{comment['path']}", strip=False)
    else:
        try:
            with open(os.path.join(git("rev-parse", "--show-toplevel"), comment["path"]), encoding="utf-8", errors="replace") as f:
                text = f.read()
        except OSError:
            text = ""
    first, last = comment["range"]
    return text.split("\n")[first - 1:min(last, first + 9)]


def message(comments):
    """The message to the agent: comments is [(what they compare with, comment)]."""
    parts = []
    for n, (against, c) in enumerate(comments, 1):
        first, last = c["range"]
        where = f"{c['path']}:{first}" + f"-{last}" * (last > first)
        where += " (removed)" * (c["side"] == "old") + " (in the last commit)" * ("..." in against)
        parts.append("\n".join([f"{n}. {where}", *(f"> {line}" for line in about_code(c, against)), c["text"].strip()]))
    return ("[herdr-team] The user has looked at your changes in the git diff window and commented on them. Handle every comment; the "
            "line numbers are from that moment.\n\n" + "\n\n".join(parts))


def send(comments):
    """The comments to the agent, in one message. Says it only if they did not get there at once."""
    env = os.environ
    try:  # a session of its own: what the agent can't take now waits in the background after the window is closed
        done = subprocess.run([env["HERDR_TEAM_SCRIPT"], "--comments", env["HERDR_TEAM"], env["HERDR_TEAM_AGENT"]],
                              input=message(comments), capture_output=True, encoding="utf-8", errors="replace", timeout=60,
                              start_new_session=True)
        said, failed = (done.stdout + done.stderr).strip(), done.returncode != 0
    except (OSError, subprocess.SubprocessError) as e:
        said, failed = str(e), True
    if failed:
        said = f"The comments were not sent: {said}\n\n{message(comments)}"
    if said:
        write(1, b"\x1b[2J\x1b[H")
        say(said)


def viewer(tmp, against, comments=()):
    """Command line of the diff viewer, None if there is none. comments: the user's own from before, to be seen there again."""
    if os.environ.get("HERDR_TEAM_DIFF"):
        return ["sh", "-c", os.environ["HERDR_TEAM_DIFF"], "sh", against]
    hunk = shutil.which("hunk")
    # no --watch: in a long session it takes more and more memory, and this window is a quick look
    if not hunk:
        return None
    options = subprocess.run([hunk, "diff", "--help"], capture_output=True, encoding="utf-8", errors="replace").stdout
    no_watch = ["--no-watch"] * ("--no-watch" in options)  # Hunk 0.23 has no such option and does not watch by itself
    look = ["--theme", theme(), "--transparent-bg"] if theme() else []
    place = ["--extension", os.path.join(os.path.dirname(os.path.realpath(__file__)), "remember-place.mjs")]
    if "--extension " not in options:
        os.environ.pop("HERDR_TEAM_SCRIPT", None)
    if recipient():
        place += ["--extension", os.path.join(os.path.dirname(os.path.realpath(__file__)), "comments.mjs")]
    argv = [hunk, "diff", *([against] if against else []), *no_watch, "--sidebar", *look, *(place if "--extension " in options else [])]
    about = notes(against) if against else None
    if comments:
        about = about or {"version": 1, "files": []}
        for c in comments:
            files = {f["path"]: f["annotations"] for f in about["files"]}
            if c["path"] not in files:
                about["files"].append({"path": c["path"], "annotations": files.setdefault(c["path"], [])})
            files[c["path"]].append({c["side"] + "Range": c["range"], "summary": c["text"], "author": "you"})
    if about:
        with open(os.path.join(tmp, "notes.json"), "w", encoding="utf-8") as f:
            json.dump(about, f)
        argv += ["--agent-context", f.name, "--agent-notes"]
    return argv


def write(fd, data):
    while data:
        data = data[os.write(fd, data):]


def resize(fd, size):
    fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", max(1, size.lines - 1), max(20, size.columns), 0, 0))


def count(n):
    return f"{n} comment{'s' * (n != 1)}"


def question(n):
    """The bottom row when the window is to be closed and there are comments."""
    return f"Enter - send {count(n)} to {recipient()}   x - close without sending   any other key - back to the diff"


def bar(options, shown, columns, hint=""):
    """The bottom row: what is shown and what else there is. Returns it and the columns of what is not shown."""
    row, at, other = "\x1b[0m\x1b[2K", 1, range(0)
    hints = [hint] * bool(hint) + ["Ctrl+T or a click switches"] * (len(options) > 1)
    for what, name in options + [(None, h) for h in hints]:
        text = f" {name} " if what is None else f" {'●' if what == shown else '○'} {name} "
        text = text[:max(0, columns - at)]
        if what not in (None, shown):
            other = range(at, at + len(text))
        row += f"\x1b[{1 if what == shown else 2}m{text}\x1b[0m"
        at += len(text)
    return row, other


def meant(data, size, other, writing=False):
    """What a key or a click is for: "close" (Esc), "switch" (Ctrl+T, the bottom row), None: for the viewer, like
    everything while a comment is being written there."""
    if writing:
        return None
    clicks = [(int(x), int(y)) for b, x, y in MOUSE.findall(data) if b == b"0"]
    if ESC.fullmatch(data):
        return "close"
    return "switch" if SWITCH.fullmatch(data) or any(y == size.lines and x in other for x, y in clicks) else None


def say(text):
    """A message instead of the diff, until a key or a click."""
    write(1, ("\r\n  " + text.replace("\n", "\r\n  ") + "\r\n\r\n  Any key closes the window.").encode())
    os.read(0, 1024)


def ask(n):
    """Hunk has quit and there are comments: returns "send", "close" or "back"."""
    size = os.get_terminal_size()
    write(1, f"\x1b[2J\x1b[{size.lines};1H{bar([(None, question(n))], None, size.columns)[0]}".encode())
    data = os.read(0, 1024)
    return "send" if ENTER.fullmatch(data) else "close" if not data or DROP.fullmatch(data) else "back"


def show(argv, options, shown, tmp, before):
    """Run the viewer in a terminal of its own, one row lower than the window, until it quits or the window has something
    else to do. before: how many comments there are already. Returns its exit status, or "close", "send" (the comments, and
    close), or "switch": show the other changes."""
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
    # the viewer scrolls only its own rows
    write(1, f"\x1b[2J\x1b[1;{size.lines - 1}r\x1b[?1000h\x1b[?1006h".encode())
    mouse = drawn = asked = False
    cancelled = None  # what comments.mjs had said when Esc closed the box of a comment: it is not told about that
    last = None
    try:
        while True:
            size = os.get_terminal_size()
            state = written(tmp)
            writing, n = state[0] and state != cancelled, before + len(state[1])
            hint = "" if not recipient() else "Ctrl+S saves the comment, Esc drops it" if writing else \
                f"{count(n)} for {recipient()}: Esc to send" if n else f"c - comment for {recipient()}"
            row, other = bar([(None, question(n))] if asked else options, shown, size.columns, "" if asked else hint)
            if row != last:
                last, drawn = row, False
            ready = select.select([0, fd], [], [], 0.05 if not drawn else 0.3 if recipient() else None)[0]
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
            elif not ready and not drawn:  # a pause in the output: not in the middle of an escape sequence
                drawn = True
                write(1, f"\x1b7\x1b[1;{size.lines - 1}r\x1b[{size.lines};1H{row}\x1b8".encode())
            if 0 in ready:
                data = os.read(0, 4096)
                if data == b"\x1b" and select.select([0], [], [], 0.05)[0]:  # the start of a longer key sequence
                    data += os.read(0, 4096)
                todo = meant(data, size, other, writing) if data else "close"
                if asked and data:
                    if MOUSE.search(data):  # a click or only a move of the mouse is no answer
                        continue
                    todo, asked = "send" if ENTER.fullmatch(data) else "close" if DROP.fullmatch(data) else None, False
                    if not todo:
                        continue
                elif todo == "close" and data and n:
                    asked = True
                    continue
                if todo:
                    os.killpg(pid, signal.SIGTERM)
                    return todo
                if writing and ESC.fullmatch(data):
                    cancelled = state
                if recipient():
                    data = b"\x13" if writing and SAVE.fullmatch(data) else b"c" if not writing and COMMENT.fullmatch(data) else data
                write(fd, data if mouse else MOUSE.sub(b"", data))
    finally:
        signal.signal(signal.SIGWINCH, signal.SIG_DFL)
        os.close(fd)
        write(1, RESET.encode())


def main():
    os.environ["GIT_OPTIONAL_LOCKS"] = "0"  # the agent may be committing right now
    os.environ["HUNK_MCP_DISABLE"] = "1"  # no Hunk daemon: it would stay in memory after the window is closed
    old = termios.tcgetattr(0)
    tty.setraw(0)
    try:
        if not git("rev-parse", "--show-toplevel"):
            return say(f"No git repository in {os.getcwd()}")
        shown, status, comments = None, "switch", []
        while status in ("switch", "back"):
            options = views()  # again each time: the agent may have committed
            if status == "switch" or shown not in dict(options):
                shown = next((what for what, _ in options if what != shown), shown)
            with tempfile.TemporaryDirectory() as tmp:
                os.environ["HERDR_TEAM_COMMENTS"] = os.path.join(tmp, "comments.json")
                argv = viewer(tmp, shown, [c for what, c in comments if what == shown])
                if not argv:
                    return say("Hunk shows the changes here, and it is not installed:\n\n  brew install hunk\n  npm install -g hunkdiff")
                status = show(argv, options, shown, tmp, len(comments))
                comments += [(shown, c) for c in written(tmp)[1]]
            if comments and isinstance(status, int):  # Hunk has quit by itself, on q
                status = ask(len(comments))
        if status == "send":
            return send(comments)
        if status != "close" and status:
            say(f"{os.path.basename(argv[0])} has quit with status {status}. If it is an old version of Hunk: hunk update")
    finally:
        termios.tcsetattr(0, termios.TCSADRAIN, old)


if __name__ == "__main__":
    main()
