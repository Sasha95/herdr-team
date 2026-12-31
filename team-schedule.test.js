const test = require("node:test");
const assert = require("node:assert");
const { execFileSync, spawn } = require("node:child_process");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const script = path.join(__dirname, "team-schedule.py");

// a throwaway team "app" (web is the lead, api) and a fake herdr: statuses come from HOME/web and HOME/api,
// prompts go to HOME/prompts, HOME/blocked makes them fail
function setup(schedule) {
  const home = fs.mkdtempSync(path.join(os.tmpdir(), "team-schedule-"));
  const fake = path.join(home, "herdr");
  fs.writeFileSync(
    fake,
    `#!/bin/sh
case "$1 $2" in
  "agent list")
    printf '{"result":{"agents":['; sep=
    for n in web api; do [ -f '${home}'/$n ] && printf '%s{"name":"%s","agent_status":"%s"}' "$sep" $n "$(cat '${home}'/$n)" && sep=,; done
    echo ']}}' ;;
  "agent prompt")
    if [ -f '${home}/blocked' ]; then echo '{"error":{"code":"agent_blocked"}}'; exit 1; fi
    printf '%s\\n%s\\n---\\n' "$3" "$4" >> '${home}/prompts' ;;
  "agent read") [ -f '${home}/typing' ] && printf '────\\n❯ half a sentence\\n────\\n' ;;
esac
`,
    { mode: 0o755 },
  );
  const dir = path.join(home, "state", "herdr-team", "app");
  for (const d of [dir, path.join(home, "p", "web"), path.join(home, "p", "api")]) fs.mkdirSync(d, { recursive: true });
  fs.writeFileSync(path.join(dir, "team.tsv"), `web\t${home}/p/web\tFrontend\napi\t${home}/p/api\tAPI\n`);
  const file = path.join(home, "p", "web", "app.schedule.txt"); // the lead's folder: no schedule.path is noted
  if (schedule) fs.writeFileSync(file, schedule);
  const env = { ...process.env, HOME: home, XDG_STATE_HOME: path.join(home, "state"), HERDR_BIN_PATH: fake, TZ: "UTC", HERDR_TEAM_SCHEDULE_STEP: "0.1" };
  const status = (name, s) => fs.writeFileSync(path.join(home, name), s);
  const prompts = () => (fs.existsSync(path.join(home, "prompts")) ? fs.readFileSync(path.join(home, "prompts"), "utf8").split("---\n").slice(0, -1) : []);
  // python code with the script loaded as s
  const py = (code) => execFileSync("python3", ["-c", `import importlib.util, json, sys
spec = importlib.util.spec_from_file_location("s", ${JSON.stringify(script)}); s = importlib.util.module_from_spec(spec); spec.loader.exec_module(s)
${code}`], { env, encoding: "utf8" });
  const show = () => execFileSync("python3", [script, "show", "app"], { env, encoding: "utf8" });
  return { home, dir, file, env, status, prompts, py, show };
}

const until = async (what, check) => {
  for (let i = 0; i < 100; i++) {
    if (check()) return;
    await new Promise((r) => setTimeout(r, 100));
  }
  assert.fail("timed out: " + what);
};

test("the schedule file: every kind of line, and what is wrong with the bad ones", () => {
  const { py } = setup();
  const parse = (text) => JSON.parse(py(`t, e = s.parse(${JSON.stringify(text)}, ["web", "api", "db"])
print(json.dumps([[[x["agent"], x["how"], sorted(x["arg"][0]) if x["how"] == "clock" else x["arg"], x["task"]] for x in t], e]))`));
  assert.deepStrictEqual(parse("# c\n\nweb every 2h Look  at logs\nweb daily 9:05 A b\napi mon-fri 09:00 c\napi Sat,Mon 23:59 d\napi fri-mon 1:00 e\nweb commit api f\n"), [[
    ["web", "every", 7200, "Look  at logs"], ["web", "clock", [0, 1, 2, 3, 4, 5, 6], "A b"], ["api", "clock", [0, 1, 2, 3, 4], "c"],
    ["api", "clock", [0, 5], "d"], ["api", "clock", [0, 4, 5, 6], "e"], ["web", "commit", "api", "f"],
  ], []]);
  const [tasks, errors] = parse("web daily 09:00\nnobody daily 09:00 x\nweb every 1m x\nweb every day x\nweb daily 24:00 x\nweb now 09:00 x\n" +
    "web commit nobody x\nweb commit web x\nweb commit api ok\napi commit db ok\ndb commit web x\n");
  assert.strictEqual(tasks.length, 2);
  assert.strictEqual(errors.length, 9);
  assert.match(errors[0], /^line 1: write AGENT WHEN TASK/);
  assert.match(errors[1], /^line 2: no agent "nobody"/);
  assert.match(errors[7], /^line 8: .* closes a circle/);
  assert.match(errors[8], /^line 11: .* closes a circle/);
});

test("the clock: once a time, late on the same day only, not for a time before the line was written", () => {
  const { py } = setup();
  const at = (task, last, now) => py(`from datetime import datetime
ts = lambda x: datetime.fromisoformat(x).timestamp()
t = s.parse("web ${task} x", ["web"])[0][0]
print(s.due(t, {"last": ts("${last}"), "given": []}, ts("${now}"), {}, set())[0])`).trim() === "True";
  // 2026-12-28 is a Monday
  assert.ok(!at("daily 09:00", "2026-12-27T09:00:05", "2026-12-28T08:59:59"));
  assert.ok(at("daily 09:00", "2026-12-27T09:00:05", "2026-12-28T09:00:00"));
  assert.ok(at("daily 09:00", "2026-12-27T09:00:05", "2026-12-28T17:00:00")); // the computer was asleep
  assert.ok(!at("daily 09:00", "2026-12-28T09:00:05", "2026-12-28T17:00:00")); // given already
  assert.ok(!at("daily 09:00", "2026-12-27T08:00:00", "2026-12-28T08:00:00")); // yesterday's is not made up for
  assert.ok(!at("tue-sun 09:00", "2026-12-27T09:00:05", "2026-12-28T10:00:00"));
  assert.ok(!at("every 2h", "2026-12-28T09:00:00", "2026-12-28T10:59:00"));
  assert.ok(at("every 2h", "2026-12-28T09:00:00", "2026-12-28T11:00:00"));
});

test("a task waits while the user is writing to its agent", () => {
  const { home, prompts, py } = setup("web every 1h Look at the logs\n");
  const step = (now) => py(`tasks, _ = s.load("app"); s.step("app", tasks, s.read_state("app"), {"web"}, set(), ${now})`);
  step(1e9); // the line starts counting
  fs.writeFileSync(path.join(home, "typing"), "");
  step(1e9 + 7200);
  assert.deepStrictEqual(prompts(), []);
  fs.rmSync(path.join(home, "typing"));
  step(1e9 + 7300);
  assert.strictEqual(prompts().length, 1);
});

test("a task waits while its agent has hit a usage limit", () => {
  const { dir, prompts, py } = setup("web every 1h Look at the logs\n");
  const step = (now) => py(`tasks, _ = s.load("app"); s.step("app", tasks, s.read_state("app"), {"web"}, set(), ${now})`);
  step(1e9);
  fs.writeFileSync(path.join(dir, "web.limit.json"), JSON.stringify({ ts: 1e9, until: 1e9 + 7200, text: "" }));
  step(1e9 + 7200);
  assert.deepStrictEqual(prompts(), []);
  step(1e9 + 7500); // the limit is over, some minutes ago
  assert.strictEqual(prompts().length, 1);
});

test("the background process: a due task waits for a free agent, is given once, and is sent again if it did not go through", async () => {
  const { home, dir, file, env, status, prompts, show } = setup("web daily 00:00 Run npm audit\n");
  status("web", "working");
  const id = "web daily 00:00 Run npm audit";
  fs.writeFileSync(path.join(dir, "schedule.json"), JSON.stringify({ [id]: { last: 0, given: [] } }));
  const child = spawn("python3", [script, "run", "app"], { env, stdio: ["ignore", "pipe", "pipe"] });
  let out = "";
  child.stdout.on("data", (d) => (out += d));
  child.stderr.on("data", (d) => (out += d));
  const ended = new Promise((r) => child.on("exit", r));
  try {
    await until("start", () => out.includes("started"));
    await new Promise((r) => setTimeout(r, 1000));
    assert.deepStrictEqual(prompts(), []);
    execFileSync("python3", [script, "run", "app"], { env }); // a second one ends at once

    fs.writeFileSync(path.join(home, "blocked"), "");
    status("web", "idle");
    await until("a failed attempt", () => out.includes("not sent, will try again"));
    fs.rmSync(path.join(home, "blocked"));
    await until("the task", () => prompts().length);
    await new Promise((r) => setTimeout(r, 1000));
    assert.strictEqual(prompts().length, 1);
    assert.ok(prompts()[0].startsWith(`web\n[scheduled task, daily 00:00] Run npm audit\n\nThe user has set up this task in advance, in ${file}.`));
    assert.match(show(), /web · daily 00:00 · last: \d{4}-\d\d-\d\d \d\d:\d\d · next: \w+ 00:00\nRun npm audit\n$/);
    assert.strictEqual(out.match(/line 2/), null);

    fs.appendFileSync(file, "nonsense\n"); // edits are seen at once
    await until("the error", () => out.includes("line 2: write AGENT WHEN TASK"));
    fs.renameSync(file, file + "~"); // an editor saves it: for a moment there is no file
    await new Promise((r) => setTimeout(r, 400));
    fs.renameSync(file + "~", file);
    await new Promise((r) => setTimeout(r, 1500));
    assert.strictEqual(child.exitCode, null);
    fs.rmSync(file);
    await ended;
    assert.match(out, /the schedule is gone, stopped/);
  } finally {
    child.kill();
  }
});

// git in a folder, at a given time (seconds)
const git = (folder, when, ...args) => execFileSync("git", ["-C", folder, "-c", "user.name=t", "-c", "user.email=t@t", ...args],
  { env: { ...process.env, GIT_COMMITTER_DATE: `@${when} +0000`, GIT_AUTHOR_DATE: `@${when} +0000` }, stdio: "pipe" });
const commit = (folder, when, text) => {
  fs.writeFileSync(path.join(folder, "file"), text);
  git(folder, when, "add", "file");
  git(folder, when, "commit", "-q", "-m", text);
};

test("new commits in a project: once its agent has stopped working, and not without end", () => {
  const { home, py, prompts } = setup("web commit api Check the calls\n");
  const api = path.join(home, "p", "api");
  git(api, 1000, "init", "-q", "-b", "main");
  commit(api, 1000, "old");
  const step = (now, busy = "") => py(`t, _ = s.load("app")
s.step("app", t, s.read_state("app"), {"web"}, set(${JSON.stringify(busy)}.split()), ${now})`);
  step(2000);
  assert.strictEqual(prompts().length, 0); // what was there before the line does not count
  git(api, 2100, "checkout", "-q", "-b", "exports"); // nor does a new branch without commits
  git(api, 2100, "commit", "-q", "--amend", "-m", "old, said better"); // nor a new message for the same files
  step(2100);
  assert.strictEqual(prompts().length, 0);
  commit(api, 2200, "Add POST /exports");
  step(2300, "api");
  assert.strictEqual(prompts().length, 0);
  git(api, 2300, "worktree", "add", "-q", path.join(home, "wt"), "-b", "fix");
  commit(path.join(home, "wt"), 2350, "Fix it");
  step(2400);
  step(2410);
  assert.strictEqual(prompts().length, 1);
  assert.match(prompts()[0], /^web\n\[scheduled task, new commits in api\] Check the calls\n\nNew in the repository of "api":\n\w{9} exports: commit: Add POST \/exports\n\w{9} fix: commit: Fix it\n\n/);
  for (let i = 0; i < 8; i++) {
    commit(api, 2500 + i * 10, "c" + i);
    step(2501 + i * 10);
  }
  assert.strictEqual(prompts().length, 6); // six an hour, the rest comes together later
  step(7000);
  assert.match(prompts()[6], /c5\n.*c6\n.*c7\n/);
});

test("a repository with several projects: only what changes api's own folder counts, a pull as a whole", () => {
  const { home, py, prompts, show } = setup("web commit api Check the calls\n");
  const [repo, web, api] = ["p", "p/web", "p/api"].map((d) => path.join(home, d));
  const step = (now) => py(`t, _ = s.load("app")
s.step("app", t, s.read_state("app"), {"web"}, set(), ${now})`);
  git(repo, 1000, "init", "-q", "-b", "main");
  commit(web, 1000, "first");
  step(2000);
  commit(web, 2100, "a button");
  step(2200);
  assert.strictEqual(prompts().length, 0);
  assert.strictEqual(JSON.parse(py(`print(json.dumps(s.read_state("app")))`))["web commit api Check the calls"].last, 2100); // no second look
  assert.match(show(), /last: never · next: when there are new commits in api\n/);
  git(repo, 2300, "checkout", "-q", "-b", "exports");
  commit(api, 2300, "Add POST /exports");
  commit(web, 2310, "call it");
  git(repo, 2320, "checkout", "-q", "main");
  git(repo, 2320, "merge", "-q", "exports");
  assert.match(show(), /last: never · next: as soon as web is free and api is not working\n/);
  step(2400);
  assert.strictEqual(prompts().length, 1);
  assert.match(prompts()[0], /:\n\w{9} exports: commit: Add POST \/exports\n\w{9}\.\.\w{9} main: merge exports: Fast-forward\n\n/);
});

test("a task that can't be sent: tried five times, then left until its next time; sent once if Herdr does not answer", () => {
  const { home, py, prompts } = setup("web daily 00:00 Run npm audit\n");
  const id = "web daily 00:00 Run npm audit";
  const steps = (n, patch = "") => JSON.parse(py(`${patch}
t, _ = s.load("app")
state = s.read_state("app") or {${JSON.stringify(id)}: {"last": 0, "given": []}}
s.log = lambda text: print(text, file=sys.stderr)
for i in range(${n}): s.step("app", t, state, {"web"}, set(), 1e9 + i)
print(json.dumps(s.read_state("app")))`))[id];
  fs.writeFileSync(path.join(home, "blocked"), "");
  assert.deepStrictEqual(steps(4), { last: 0, given: [], at: null, tried: 4 });
  assert.deepStrictEqual(steps(1), { last: 1e9, given: [], at: null, tried: 0 });
  fs.rmSync(path.join(home, "blocked"));
  steps(1);
  assert.strictEqual(prompts().length, 0);

  // a disk that is full: what can't be noted is not given, and it is not lost
  fs.rmSync(path.join(home, "state", "herdr-team", "app", "schedule.json"));
  const full = `real = s.write_state
def once(*a):
    s.write_state = real
    raise OSError("No space left on device")
s.write_state = once`;
  assert.throws(() => steps(1, full), /No space left/);
  assert.strictEqual(prompts().length, 0);
  const slow = `import subprocess
sent = []
def run(command, **more):
    sent.append(command)
    raise subprocess.TimeoutExpired(command, 60)
s.subprocess.run = run`;
  assert.strictEqual(steps(3, slow).last, 1e9); // it may have arrived: not sent again
});

test("the background process outlives a night's sleep, a full disk and an unreadable file", () => {
  const { py, prompts, status, file, dir } = setup("web daily 00:00 Run npm audit\n");
  fs.writeFileSync(path.join(dir, "schedule.json"), JSON.stringify({ "web daily 00:00 Run npm audit": { last: 0, given: [] } }));
  // `steps` steps of the process, `before` runs ahead of each with its number n
  const run = (steps, before) => py(`import time, types
n = 0
def ahead():
${before.split("\n").map((l) => "    " + l).join("\n")}
def sleep(x):
    global n
    n += 1
    if n >= ${steps}: sys.exit()
    ahead()
s.time = types.SimpleNamespace(time=time.time, monotonic=time.monotonic, sleep=sleep)  # subprocess has its own sleeps
ahead()
s.run("app")`);
  // Herdr does not answer at first, and eight hours pass between two steps
  assert.doesNotMatch(run(4, "now = 1.8e9 + n * 28800\ns.time.time = lambda: now"), /stopped/);
  status("web", "idle");
  const out = run(6, `real = s.write_state if n == 0 else real_write
globals()["real_write"] = real
def full(*a): raise OSError(28, "No space left on device")
s.write_state = full if n < 3 else real`);
  assert.strictEqual(out.match(/nothing can be given now: .*No space left on device/g).length, 1); // said once
  assert.strictEqual(prompts().length, 1);
  fs.writeFileSync(file, Buffer.from([0x77, 0x65, 0x62, 0x20, 0xcf, 0xf0, 0xe8, 0x0a])); // not UTF-8
  assert.match(run(2, "pass"), /line 1: write AGENT WHEN TASK/);
});

test("herdr-team starts the process with the team, and shows the schedule", async () => {
  const { home, dir, env, status } = setup();
  const hooks = path.join(home, ".claude", "hooks");
  fs.mkdirSync(hooks, { recursive: true });
  fs.copyFileSync(script, path.join(hooks, "team-schedule.py"));
  const team = (...args) => execFileSync("sh", [path.join(__dirname, "herdr-team"), ...args], { env, encoding: "utf8", stdio: ["ignore", "pipe", "pipe"] });
  fs.writeFileSync(path.join(home, "app.txt"), "web ~/p/web Frontend\n");
  team(path.join(home, "app.txt"));
  assert.throws(() => team(path.join(home, "app.schedule.txt")), /is the schedule of a team/);
  const file = path.join(fs.realpathSync(home), "app.schedule.txt"); // next to the team file
  assert.ok(team("--schedule", "app").startsWith("No schedule yet. Write it to "));
  assert.ok(!fs.existsSync(path.join(dir, "schedule.log"))); // nothing to run
  fs.writeFileSync(file, "web every 2h Look at the logs\nweb daily x\n");
  status("web", "idle");
  try {
    assert.ok(team(path.join(home, "app.txt")).includes("app.schedule.txt: line 2: write AGENT WHEN TASK"));
    const log = () => fs.readFileSync(path.join(dir, "schedule.log"), "utf8");
    await until("start", () => log().includes("started"));
    const shown = team("--schedule", "app");
    assert.match(shown, /web · every 2h · last: never · next: \w+ \d\d:\d\d\nLook at the logs\n\n⚠ line 2: write AGENT WHEN TASK[^\n]*\n\nWhat was given and when: .*schedule\.log\n$/);
    assert.ok(!shown.includes("being watched"));
    assert.throws(() => team("--schedule", "nope"), /no such team: nope/);
    fs.rmSync(file);
    await until("stop", () => log().includes("the schedule is gone, stopped"));
  } finally {
    fs.rmSync(file, { force: true });
  }
});
