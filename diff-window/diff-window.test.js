const test = require("node:test");
const assert = require("node:assert");
const { execFileSync } = require("node:child_process");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const script = path.join(__dirname, "diff-window.py");

// Runs the window in a terminal of 100x30 in a git repository, against a fake hunk that prints its arguments and the size
// of its terminal, then waits. Types `input` once the ✕ is there; of several inputs, the next one when it is drawn again.
// Returns the screen output and what hunk was given.
function setup() {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "diff-window-"));
  const [repo, bin] = ["repo", "bin"].map((d) => path.join(dir, d));
  fs.mkdirSync(repo);
  fs.mkdirSync(bin);
  const git = (...args) => execFileSync("git", ["-c", "user.name=t", "-c", "user.email=t", ...args], { cwd: repo, encoding: "utf8" });
  git("init", "-q", "-b", "main");
  const hunk = (body = "sleep 20") => {
    const text = `#!/bin/sh\n[ "$2" = --help ] && { echo "\${HUNK_HELP---no-watch}"; exit; }\necho "args: $*"\necho "size: $(stty size)"\necho "daemon off: $HUNK_MCP_DISABLE"\n${body}\n`;
    fs.writeFileSync(path.join(bin, "hunk"), text, { mode: 0o755 });
  };
  const run = (input, { cwd = repo, config = "", env = {} } = {}) => {
    fs.mkdirSync(path.join(dir, "herdr"), { recursive: true });
    fs.writeFileSync(path.join(dir, "herdr", "config.toml"), config);
    const driver = `
import fcntl, os, pty, select, struct, sys, termios, time
pid, fd = pty.fork()
if pid == 0:
    fcntl.ioctl(0, termios.TIOCSWINSZ, struct.pack("HHHH", 30, 100, 0, 0))
    os.chdir(sys.argv[2])
    os.execvp("python3", ["python3", sys.argv[1]])
out, keys, seen, end = b"", sys.argv[3:], 0, time.time() + 10
while time.time() < end:
    if select.select([fd], [], [], 0.1)[0]:
        try:
            chunk = os.read(fd, 65536)
        except OSError:
            break
        if not chunk:
            break
        out += chunk
    elif keys and ("✕".encode() in out[seen:] or b"Any key" in out[seen:]):
        seen = len(out)
        os.write(fd, keys.pop(0).encode())
print("closed" if time.time() < end else "still open")
print(out.decode("utf-8", "replace"))
`;
    const PATH = [bin, ...process.env.PATH.split(":").filter((p) => !fs.existsSync(path.join(p, "hunk")))].join(":");
    return execFileSync("python3", ["-c", driver, script, cwd, ...[input].flat()], {
      env: { ...process.env, XDG_CONFIG_HOME: dir, HERDR_CONFIG_PATH: "", HERDR_TEAM_DIFF: "", PATH, ...env },
      encoding: "utf8",
    });
  };
  return { dir, repo, git, hunk, run };
}

test("Hunk with the changes and Herdr's theme; Esc and a click on the ✕ close the window", () => {
  const { repo, git, hunk, run } = setup();
  hunk();
  fs.writeFileSync(path.join(repo, "a"), "1\n");
  git("add", "a");
  git("commit", "-qm", "one");
  fs.writeFileSync(path.join(repo, "a"), "2\n");

  const seen = run("\x1b", { config: '[theme]\nname = "tokyo-night"\n' });
  assert.match(seen, /^closed/);
  assert.match(seen, /args: diff HEAD --no-watch --sidebar --theme tokyo-night --transparent-bg\r/);
  assert.doesNotMatch(run("\x1b", { env: { HUNK_HELP: "an older Hunk" } }), /--no-watch/);
  assert.match(seen, /size: 29 96\r/); // the ✕ has the other 4 columns, the switch the last row
  assert.match(seen, /daemon off: 1\r/);
  const plain = run("\x1b[<0;99;1M"); // no theme in Herdr's config: Hunk's own look
  assert.match(plain, /^closed[^]*args: diff HEAD --no-watch --sidebar\r/);
  assert.match(run("\x1b", { env: { HUNK_HELP: "--extension <path>" } }), /--sidebar --extension \S+\/remember-place\.mjs\r/);

  // everything is committed: on a branch its commits, on the main branch nothing
  git("switch", "-qc", "feature");
  git("commit", "-qam", "two");
  assert.match(run("\x1b"), /args: diff main\.\.\.HEAD /);
  git("switch", "-q", "main");
  assert.match(run("\x1b"), /args: diff HEAD /);
});

test("switches between the uncommitted changes and the commits of the branch", () => {
  const { repo, git, hunk, run } = setup();
  hunk();
  // what hunk compared, one after another, and the bottom row of each
  const shown = (...input) => {
    const seen = run([...input, "\x1b"]);
    assert.match(seen, /^closed/);
    const rows = seen.split("args: diff ").slice(1).map((s) => s.slice(s.lastIndexOf("\x1b[30;1H")).replace(/\x1b(\[[\d;?<]*[A-Za-z]|8)/g, "").trim());
    return [...seen.matchAll(/args: diff (\S+)/g)].map((m, i) => [m[1], rows[i].split(/\s{2,}/)]);
  };
  const write = (name) => fs.writeFileSync(path.join(repo, name), "1\n");
  git("commit", "-qm", "one", "--allow-empty");
  assert.deepStrictEqual(shown(), [["HEAD", ["● uncommitted: 0 files"]]]);
  git("switch", "-qc", "feature");
  for (const name of ["a", "b"]) {
    write(name);
    git("add", ".");
    git("commit", "-qm", name);
  }
  assert.deepStrictEqual(shown(), [["main...HEAD", ["● 2 commits since main"]]]);

  write("c");
  const hint = "Ctrl+T or a click switches";
  const uncommitted = ["HEAD", ["● uncommitted: 1 file", "○ 2 commits since main", hint]];
  const branch = ["main...HEAD", ["○ uncommitted: 1 file", "● 2 commits since main", hint]];
  assert.deepStrictEqual(shown("\x14", "\x1b[1077;5u"), [uncommitted, branch, uncommitted]); // the second one is Ctrl+Е
  assert.deepStrictEqual(shown("\x1b[<0;30;30M", "\x1b[<0;5;30M"), [uncommitted, branch, uncommitted]);
  assert.deepStrictEqual(shown("\x1b[<0;5;30Mj"), [uncommitted]); // a click on what is shown already
});

test("what the agent wrote in the journal stands next to its changes", () => {
  const { dir, repo, git, hunk, run } = setup();
  hunk(`for a; do case $a in */notes.json) cp "$a" '${dir}/notes.json' ;; esac; done; sleep 20`);
  const write = (name, text) => fs.writeFileSync(path.join(repo, name), text);
  const journal = path.join(dir, "journal.jsonl");
  const log = (entries) =>
    fs.writeFileSync(journal, entries.map((e) => JSON.stringify({ ts: Date.now() / 1000 + 5, agent: "api", branch: "main@1", dirty: true, ...e }) + "\n").join(""));
  const env = { HERDR_TEAM_AGENT: "api", HERDR_TEAM_JOURNAL: journal, TZ: "UTC" };
  const notes = () => {
    fs.rmSync(path.join(dir, "notes.json"), { force: true });
    const seen = run("\x1b", { env });
    if (!fs.existsSync(path.join(dir, "notes.json"))) return assert.doesNotMatch(seen, /agent-/);
    assert.match(seen, /--agent-context \S+notes\.json --agent-notes\r/);
    const files = JSON.parse(fs.readFileSync(path.join(dir, "notes.json"), "utf8")).files;
    return files.map((f) => [f.path, ...f.annotations.map(({ author, ...n }) => (assert.match(author, /^api · \d\d\.\d\d \d\d:\d\d$/), n))]);
  };
  write("a.ts", "1\n2\n3\n");
  write("gone.ts", "x\n");
  fs.mkdirSync(path.join(repo, "src"));
  write("src/b.ts", "1\n-- 2\n3\n");
  git("add", ".");
  git("commit", "-qm", "one");
  write("a.ts", "1\n2\nthree\n");
  write("src/b.ts", "1\n++ two\n3\n");
  write("новый.ts", "n\n");
  fs.rmSync(path.join(repo, "gone.ts"));
  log([
    { text: "Added exports\n\nWhy: it's slow\n- src/b.ts: escapes commas\n`новый.ts` — the queue\ngone.ts: not used\nother.ts: is not in the diff" },
    { agent: "web", text: "not mine" }, { branch: "old@1", text: "another branch" }, { ts: 1, text: "long ago" }, { dirty: false, text: "committed" },
  ]);
  assert.deepStrictEqual(notes(), [
    ["a.ts", { newRange: [3, 3], summary: "Added exports", rationale: "Why: it's slow\nother.ts: is not in the diff" }],
    ["gone.ts", { oldRange: [1, 1], summary: "not used" }],
    ["src/b.ts", { newRange: [2, 2], summary: "escapes commas" }],
    ["новый.ts", { newRange: [1, 1], summary: "the queue" }],
  ]);
  // the commits of a branch: whatever was recorded on it
  git("switch", "-qc", "feature");
  git("add", ".");
  git("commit", "-qm", "two");
  log([{ branch: "feature@2", dirty: false, text: "b.ts: escapes commas" }]);
  assert.deepStrictEqual(notes().map((f) => f.length), [1, 1, 2, 1]);
  log([]);
  notes();
});

test("the window opens again at the file and hunk where it was closed", async () => {
  process.env.XDG_STATE_HOME = fs.mkdtempSync(path.join(os.tmpdir(), "diff-window-"));
  const { default: extension } = await import("./remember-place.mjs");
  const files = ["a", "b"].map((name) => ({ id: `id-${name}`, path: name }));
  // Opens the window with these files, then goes to `next`. Returns what the extension selected.
  const open = (shown, next) => {
    const on = {}, selected = [];
    extension({ on: (event, handler) => (on[event] = handler) });
    on.hunk_viewed({ file: shown[0], hunkIndex: 0 }); // Hunk starts at the top
    on.changeset_loaded({ changeset: { files: shown } }, { navigation: { selectHunk: (...to) => selected.push(to) } });
    if (next) on.hunk_viewed(next);
    return selected;
  };
  assert.deepStrictEqual(open(files, { file: files[1], hunkIndex: 2 }), []);
  assert.deepStrictEqual(open(files), [["id-b", 2]]);
  assert.deepStrictEqual(open([files[0]]), []); // the file is not in the diff any more
});

test("other keys and clicks go to the viewer, which may be another one", () => {
  const { git, run } = setup();
  git("commit", "-qm", "one", "--allow-empty");
  const echo = 'printf "\\033[?1000h"; echo "against $1"; stty raw -echo; dd bs=1 count=$N 2>/dev/null | od -An -c; exit 0';
  const seen = run("j\x1b[<0;50;9M\x1b[A", { env: { HERDR_TEAM_DIFF: echo, N: "14" } });
  assert.match(seen, /^closed[^]*against HEAD\r/);
  assert.match(seen.replace(/\s+/g, ""), /j033\[<0;50;9M033\[A/);
});

test("says why there is nothing to show", () => {
  const { dir, git, hunk, run } = setup();
  assert.match(run("x", { cwd: dir }), /^closed[^]*No git repository in/);
  git("commit", "-qm", "one", "--allow-empty");
  assert.match(run("x"), /^closed[^]*brew install hunk/);
  hunk("exit 3");
  assert.match(run("x"), /^closed[^]*hunk has quit with status 3/);
});
