const test = require("node:test");
const assert = require("node:assert");
const { execFileSync } = require("node:child_process");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const self = path.join(__dirname, "herdr-team");

// a throwaway HOME with a fake herdr: "api" already runs; the first agent start finds the new shell busy;
// the team workspace appears once created; a split gives pane w1:p9
function setup() {
  const home = fs.mkdtempSync(path.join(os.tmpdir(), "herdr-team-"));
  const fake = path.join(home, "herdr");
  fs.writeFileSync(
    fake,
    `#!/bin/sh
printf '%s\\n' "$*" >> '${home}/calls'
case "$1 $2" in
  "api snapshot") echo '{"result":{"snapshot":{"agents":[{"name":"api","pane_id":"w9:p1"}]}}}' ;;
  "workspace list")
    if [ -f '${home}/space' ]; then echo '{"result":{"workspaces":[{"workspace_id":"w0","label":"web"},{"workspace_id":"w1","label":"app"}]}}'
    else echo '{"result":{"workspaces":[{"workspace_id":"w0","label":"web"}]}}'; fi ;;
  "workspace create") touch '${home}/space'; echo '{"result":{"root_pane":{"pane_id":"w1:p1"},"tab":{"tab_id":"w1:t1"}}}' ;;
  "tab create") echo '{"result":{"root_pane":{"pane_id":"w1:p2"}}}' ;;
  "pane split") echo '{"result":{"pane":{"pane_id":"w1:p9"}}}' ;;
  "agent start")
    if [ -f '${home}/asks' ]; then echo '{"error":{"message":"timed out"}}'
    elif [ -f '${home}/busy' ]; then echo '{"result":{"type":"agent_started"}}'
    else touch '${home}/busy'; echo '{"error":{"code":"agent_pane_busy"}}'; fi ;;
  "agent prompt") if [ "$3" = "$(cat '${home}/blocked' 2>/dev/null)" ]; then echo '{"error":{"code":"agent_blocked"}}'; exit 1; fi ;;
  "notification show") # exit status 0 also when nothing is shown
    if [ -f '${home}/old' ]; then exit 2; fi
    why=$(cat '${home}/toast' 2>/dev/null || echo shown)
    [ "$why" = shown ] && shown=true || shown=false
    [ -f '${home}/always' ] || rm -f '${home}/toast'
    echo '{"result":{"reason":"'$why'","shown":'$shown'}}' ;;
  "agent get") printf '{"result":{"agent":{"agent_status":"%s"}}}' "$(cat '${home}/status' 2>/dev/null || echo idle)" ;;
  "agent read") # Claude Code's input box: what the user writes there is in HOME/typing-AGENT, else the dim hint; or its question
    if [ -f '${home}/asking-'"$3" ]; then printf ' Do you want to proceed?\\n ❯ 1. Yes\\n   2. No\\n\\n Esc to cancel · Tab to amend\\n'; exit; fi
    printf '\\033[38;2;136;136;136m────\\033[0m\\n❯ %s\\n\\033[38;2;136;136;136m────\\033[0m\\n' \
      "$(cat '${home}/typing-'"$3" 2>/dev/null || printf '\\033[2mTry it\\033[0m')" ;;
esac
`,
    { mode: 0o755 },
  );
  const runIn = (input, { cwd = home, ...extra }, ...args) =>
    execFileSync("sh", [self, ...args], {
      env: {
        ...process.env, HOME: home, XDG_STATE_HOME: path.join(home, "state"), HERDR_BIN_PATH: fake, TZ: "UTC",
        CLAUDE_CONFIG_DIR: "", CLAUDE_CODE_SESSION_ID: "", HERDR_TEAM_CLEAR_DELAY: "0", HERDR_TEAM_NOTIFY_DELAY: "0", ...extra,
      },
      cwd,
      input,
      encoding: "utf8",
      stdio: ["pipe", "pipe", "pipe"],
    });
  const run = (...args) => runIn("", {}, ...args);
  const teamFile = (name, text) => {
    fs.writeFileSync(path.join(home, name + ".txt"), text);
    return path.join(home, name + ".txt");
  };
  const state = (...p) => path.join(home, "state", "herdr-team", ...p);
  const read = (...p) => fs.readFileSync(state(...p), "utf8");
  const allow = (...p) => JSON.parse(read(...p)).permissions.allow;
  return { home, run, runIn, teamFile, state, read, allow };
}

// what the starts print, sorted: they run at the same time
const lines = (out) => out.trim().split("\n").sort();

const app = "# name path role\nweb  ~/web   Next.js frontend: pages,  components\n\napi  ~/api   Node.js API\nworker ~/worker Background jobs\n";
const may = (...names) => names.flatMap((n) => [`Bash(herdr agent prompt ${n}:*)`, `Bash(herdr agent wait ${n}:*)`]);
const own = (team, name) => [`Bash(${self} --done ${team} ${name}:*)`, `Bash(${self} --journal ${team}:*)`, `Bash(${self} --session:*)`,
  `Bash(${self} --serious ${team} ${name}:*)`, `Bash(${self} --solved ${team} ${name}:*)`, `Bash(${self} --problems ${team})`, "Skill(live-check)", `Read(/${path.join(__dirname, "README.md")})`];
const leads = (team, name) => [`Bash(${self} --teams)`, `Bash(${self} --job ${team} ${name}:*)`, `Bash(${self} --jobs ${team})`, `Bash(${self} --stop-job ${team}:*)`, "Skill(herdr-team:job)"];

test("starts missing teammates with team rules, leaves running ones alone, opens the graph by the lead", () => {
  const { home, run, teamFile, state, read, allow } = setup();
  fs.mkdirSync(path.join(home, ".claude", "hooks"), { recursive: true });
  fs.writeFileSync(path.join(home, ".claude", "hooks", "agent-graph.py"), "");
  const out = lines(run(teamFile("app", app)));

  const rules = state("app");
  const start = (name, pane) =>
    `agent start ${name} --kind claude --pane ${pane} -- --name ${name} --append-system-prompt-file ${rules}/${name}.md --settings ${rules}/${name}.settings.json`;
  assert.deepStrictEqual(out, ["api: already running", `web: agent_started (w1:p1, ${home}/web)`, `worker: agent_started (w1:p2, ${home}/worker)`]);
  // the agents start at the same time, so only the order of the other calls is fixed
  const calls = fs.readFileSync(path.join(home, "calls"), "utf8").trim().split("\n");
  const starts = calls.filter((c) => c.startsWith("agent start"));
  // only the lead gets the lead's skills
  assert.deepStrictEqual([...new Set(starts)].sort(), [`${start("web", "w1:p1")} --plugin-dir ${rules}/lead-skills`, start("worker", "w1:p2")]);
  assert.ok(starts.length > 2); // one found its shell busy and was repeated
  assert.deepStrictEqual(calls.filter((c) => !c.startsWith("agent start")), [
    "api snapshot",
    "workspace list",
    `workspace create --cwd ${home}/web --label app --no-focus`,
    "tab rename w1:t1 web",
    "pane rename w1:p1 web",
    "pane split --pane w1:p1 --direction right --no-focus",
    `pane run w1:p9 python3 '${home}/.claude/hooks/agent-graph.py' --team 'app'`,
    "api snapshot",
    "api snapshot",
    "workspace list",
    `tab create --workspace w1 --cwd ${home}/worker --label worker --no-focus`,
    "pane rename w1:p2 worker",
  ]);
  // every teammate may message and wait for each of the others; the lead (first line) may also list the teams
  assert.deepStrictEqual(allow("app", "web.settings.json"), [...may("api", "worker"), ...own("app", "web"), ...leads("app", "web")]);
  assert.deepStrictEqual(allow("app", "worker.settings.json"), [...may("web", "api"), ...own("app", "worker")]);
  // the hooks that note a new session, keep the summary of a compacted one, clear a finished one, notice an agent that has left
  // its job step or stopped on an error, and keep messages out of what the user is writing
  const { hooks } = JSON.parse(read("app", "worker.settings.json"));
  assert.deepStrictEqual(hooks, {
    PreToolUse: [{ matcher: "Bash|SendMessage", hooks: [{ type: "command", timeout: 330, command: `'${self}' --hook-send 'app' 'worker'` }] }],
    UserPromptSubmit: [{ hooks: [{ type: "command", timeout: 10, command: `'${self}' --hook-prompt 'app' 'worker'` }] }],
    SessionStart: [{ matcher: "startup|clear", hooks: [{ type: "command", timeout: 10, command: `'${self}' --hook-start 'app' 'worker'` }] }],
    PreCompact: [{ hooks: [{ type: "command", timeout: 10, command: `'${self}' --hook-compact 'app' 'worker'` }] }],
    PostCompact: [{ hooks: [{ type: "command", timeout: 10, command: `'${self}' --hook-compact 'app' 'worker'` }] }],
    Stop: [{ hooks: [{ type: "command", async: true, timeout: 60, command: `'${self}' --hook-stop 'app' 'worker'` },
      { type: "command", timeout: 30, command: `'${self}' --hook-step 'app' 'worker'` }] }],
    StopFailure: [{ hooks: [{ type: "command", timeout: 30, command: `'${self}' --hook-error 'app' 'worker'` }] }],
  });
  // the graph's status line reports branch and context use of every teammate
  for (const name of ["worker", "web"]) {
    const command = `python3 '${home}/.claude/hooks/agent-graph.py' statusline 'app' '${name}'`;
    assert.deepStrictEqual(JSON.parse(read("app", name + ".settings.json")).statusLine, { type: "command", command });
    // its terminal still says what it is doing, the graph shows that: not the name it was started with
    assert.strictEqual(JSON.parse(read("app", name + ".settings.json")).terminalTitleFromRename, false);
  }
  assert.strictEqual(read("app", "team.tsv"), `web\t${home}/web\tNext.js frontend: pages, components\napi\t${home}/api\tNode.js API\nworker\t${home}/worker\tBackground jobs\n`);
  const web = read("app", "web.md");
  assert.ok(web.startsWith(`You are agent "web" in the Herdr agent team "app". Your project: ${home}/web — Next.js frontend: pages, components.\n`));
  assert.ok(web.includes(`\n- "api": ${home}/api — Node.js API\n- "worker": ${home}/worker — Background jobs\n\nTeam rules:`));
  assert.ok(!web.includes('- "web"'));
  assert.ok(web.includes('herdr agent prompt <name> "[from web] <text>"'));
  // the hooks and permissions above are for Bash: another tool that runs commands would go around them
  for (const name of ["web", "worker"]) assert.match(read("app", name + ".md"), /with the Bash tool only:\n  herdr agent prompt [^]*never through another tool that runs code \(such as ctx_execute/);
  assert.ok(web.includes("\n6. You are the lead of team \"app\": only you talk to other Herdr teams."));
  assert.ok(web.includes(`\nOther Herdr teams (fresh list: ${self} --teams):\nnone yet\n`));
  assert.match(web, new RegExp(`with a timeout of 600000: ${self} --done app web "<summary>"\\. It first runs the check of your project[^\n]* Your own session is not cleared after it\\.`));
  assert.ok(web.includes("\n9. The user reports bugs and inaccuracies to you."));
  // the rule says when to start a job, the skill says how
  assert.ok(web.includes("\n10. When a task needs several agents one after another") && web.includes("use the skill herdr-team:job"));
  assert.ok(!web.includes("--job app web"));
  assert.strictEqual(JSON.parse(read("app", "lead-skills/.claude-plugin/plugin.json")).name, "herdr-team");
  const skill = read("app", "lead-skills/skills/job/SKILL.md");
  assert.match(skill, /^---\nname: job\ndescription: .+\n---\n/);
  assert.ok(skill.includes(`${self} --job app web "<what the user asked for>" <name> "<task>"`) && skill.includes(`${self} --stop-job app <job>`));
  const worker = read("app", "worker.md");
  assert.ok(!worker.includes("herdr-team:job"));
  // everyone checks live, and a test password stays out of git
  for (const rules of [web, worker]) assert.match(rules, /skills\/live-check\/SKILL\.md[^]*without a sign-in needs no login[^]*git check-ignore test-login\.local/);
  // only the lead asks the user about a new task before the work starts
  assert.ok(/\n11\. Before you do or hand out a new task from the user.*always tell them in a line or two how you understood it/.test(web) && !worker.includes("\n11. "));
  assert.match(worker, new RegExp(`${self} --done app worker "<summary>"\\. [^\n]* End your turn after it: the session is cleared`));
  assert.ok(worker.includes(`${self} --session <session id> [word]`) && !worker.includes("\n9. "));
  assert.ok(worker.includes(`- "web": ${home}/web — Next.js frontend: pages, components\n- "api": ${home}/api — Node.js API\n`));
  assert.ok(worker.includes("\n6. Don't send a task or question for another Herdr team to its members: pass it to your lead \"web\""));
  assert.ok(!worker.includes("Other Herdr teams"));
  // how serious a problem is: a member brings it to the lead, the lead decides, both can call the user
  for (const [name, rules] of [["web", web], ["worker", worker]]) assert.ok(rules.includes(`${self} --serious app ${name} "<what is wrong`));
  assert.ok(worker.includes('Write to the lead "web" ("[from worker, reply needed]")') && web.includes("It is yours to decide"));
});

test("the agents know where the README and the team file are, also when herdr-team is called by a link", () => {
  const { home, run, teamFile, read, allow } = setup();
  const readme = path.join(__dirname, "README.md");
  const file = teamFile("app", app);
  run(file);
  for (const name of ["web", "worker"]) {
    const text = read("app", name + ".md");
    assert.ok(text.includes(`is described in ${readme}:`));
    assert.ok(text.includes(`The file of this team: ${file}.`));
  }
  // started by its folder, from what is known about the team
  fs.mkdirSync(path.join(home, "web"));
  fs.mkdirSync(path.join(home, "bin"));
  fs.symlinkSync(self, path.join(home, "herdr-team"));
  fs.symlinkSync("../herdr-team", path.join(home, "bin", "herdr-team"));
  execFileSync("sh", [path.join(home, "bin", "herdr-team")], {
    cwd: path.join(home, "web"),
    env: { ...process.env, HOME: home, XDG_STATE_HOME: path.join(home, "state"), HERDR_BIN_PATH: path.join(home, "herdr") },
  });
  const text = read("app", "worker.md");
  assert.ok(text.includes(`is described in ${readme}:`) && text.includes(`The file of this team: ${file}.`));
  assert.ok(text.includes(`${path.join(home, "bin", "herdr-team")} --done app worker`));
  assert.ok(allow("app", "worker.settings.json").includes(`Read(/${readme})`));
});

// what is not in the README the agents can't find
test("the README names every command, team file line and setting", () => {
  const readme = fs.readFileSync(path.join(__dirname, "README.md"), "utf8");
  const source = ["herdr-team", "agent-graph.py", "team-schedule.py", "diff-window/diff-window.py"].map((f) => fs.readFileSync(path.join(__dirname, f), "utf8"));
  const commands = [...source[0].matchAll(/^(--[a-z-]+)\)/gm)].map((m) => m[1]).filter((c) => !c.startsWith("--hook-"));
  const flags = [...source[0].matchAll(/^    (--[a-z]+)\) /gm)].map((m) => m[1]);
  assert.ok(commands.length > 10 && flags.length === 3);
  const keys = source[0].match(/\(check\|([a-z|]+)\):/)[0].match(/[a-z]+/g).map((k) => k + ":");
  // these are for the tests, or passed by the graph to the diff window
  const inner = ["HERDR_TEAM_NOTIFY_DELAY", "HERDR_TEAM_CLEAR_DELAY", "HERDR_TEAM_SCHEDULE_STEP", "HERDR_TEAM_SCRIPT", "HERDR_TEAM_JOURNAL", "HERDR_TEAM_AGENT", "HERDR_TEAM_COMMENTS"];
  const settings = source.flatMap((s) => s.match(/HERDR_TEAM_[A-Z_]+/g) ?? []).filter((v) => !inner.includes(v));
  assert.deepStrictEqual([...new Set([...commands, ...flags, ...keys, ...settings])].filter((w) => !readme.includes(w)), []);
});

test("a second team: its lead knows the first team, both leads may message each other, members may not", () => {
  const { home, run, teamFile, read, allow } = setup();
  run(teamFile("app", app));
  run(teamFile("ops", "boss ~/boss Ops coordinator\ndb ~/db Database\n"));

  const boss = read("ops", "boss.md");
  assert.ok(boss.includes(`\n"app" — lead "web":\n- "web": ${home}/web — Next.js frontend: pages, components\n- "api": ${home}/api — Node.js API\n`));
  assert.ok(!boss.includes("none yet"));
  assert.deepStrictEqual(allow("ops", "boss.settings.json"), [...may("db", "web"), ...own("ops", "boss"), ...leads("ops", "boss")]);
  assert.deepStrictEqual(allow("ops", "db.settings.json"), [...may("boss"), ...own("ops", "db")]);
  assert.strictEqual(JSON.parse(read("ops", "db.settings.json")).statusLine, undefined); // no graph installed here
  // the first team's lead got the new lead added, once, even when the second team starts again
  run(teamFile("ops", "boss ~/boss Ops coordinator\ndb ~/db Database\n"));
  assert.deepStrictEqual(allow("app", "web.settings.json"), [...may("api", "worker"), ...own("app", "web"), ...leads("app", "web"), ...may("boss")]);
  assert.deepStrictEqual(allow("app", "api.settings.json"), [...may("web", "worker"), ...own("app", "api")]);
  assert.strictEqual(
    run("--teams"),
    `"app" — lead "web":\n- "web": ${home}/web — Next.js frontend: pages, components\n- "api": ${home}/api — Node.js API\n- "worker": ${home}/worker — Background jobs\n` +
      `"ops" — lead "boss":\n- "boss": ${home}/boss — Ops coordinator\n- "db": ${home}/db — Database\n`,
  );
});

test("the journal: finished tasks by agent, branch and session; new sessions start from it", () => {
  const { home, run, runIn, teamFile, state, read } = setup();
  run(teamFile("app", app));
  assert.strictEqual(run("--journal", "app"), "The journal is empty.\n");
  assert.strictEqual(runIn('{"source":"startup","session_id":"s0"}', {}, "--hook-start", "app", "api"), "");

  const done = (name, session, text) => runIn("", { CLAUDE_CODE_SESSION_ID: session }, "--done", "app", name, text);
  assert.match(done("api", "s1", "Added POST /exports\nWhy: \"it's\" slow"), /End your turn now/);
  assert.strictEqual(done("web", "s2", "Экспорт: кнопка"), "Saved to the team journal.\n"); // the lead keeps its session
  runIn("from `stdin` $x\n", { CLAUDE_CODE_SESSION_ID: "s3" }, "--done", "app", "worker");
  assert.throws(() => done("nobody", "s4", "x"), /no agent "nobody"/);
  assert.throws(() => done("api", "s4", " \n"), /summary is empty/);

  const all = run("--journal", "app").replace(/^\d{4}-\d\d-\d\d \d\d:\d\d/gm, "TIME");
  assert.strictEqual(all, "TIME · api · session s1\nAdded POST /exports\nWhy: \"it's\" slow\n\n" +
    "TIME · web · session s2\nЭкспорт: кнопка\n\nTIME · worker · session s3\nfrom `stdin` $x\n\n");
  assert.match(run("--journal", "app", "ЭКСПОРТ"), /^[^\n]* web · session s2\n[^\n]*\n\n$/);
  assert.strictEqual(run("--journal", "app", "nothing"), 'Nothing in the journal mentions "nothing".\n');

  // a teammate gets its own latest task, the lead the latest ones of the whole team
  const start = (name, source, id) => runIn(JSON.stringify({ source, session_id: id }), {}, "--hook-start", "app", name);
  const api = start("api", "clear", "s5");
  assert.ok(api.startsWith("Your previous task") && api.includes("session s1") && !api.includes("s2"));
  const web = start("web", "startup", "s6");
  assert.ok(["s1", "s2", "s3"].every((s) => web.includes("session " + s)));
  const { ts, ...rest } = JSON.parse(read("app", "api.session.json"));
  assert.ok(ts > 1e9);
  assert.deepStrictEqual(rest, { cleared: true, sessions: ["s0", "s5"] });
  assert.ok(fs.existsSync(state("app", "journal.jsonl")) && home);
});

// lines of a Claude Code transcript
const said = (text, more = {}) => ({ type: "user", timestamp: "2026-12-25T10:00:00Z", message: { content: text }, ...more });
const answer = (text) => ({ type: "assistant", timestamp: "2026-12-25T10:01:00Z", message: { content: [{ type: "text", text }] } });
const bash = (id, command) => ({ type: "assistant", timestamp: "2026-12-25T10:02:00Z", message: { content: [{ type: "tool_use", id, name: "Bash", input: { command } }] } });
const result = (id, content, is_error = false) => ({ type: "user", timestamp: "2026-12-25T10:03:00Z", message: { content: [{ type: "tool_result", tool_use_id: id, content, is_error }] } });
// a message that an agent has sent with Claude Code's SendMessage, as it is kept when it starts a turn
const peer = (text) => said(`Another Claude session sent a message:\n<cross-session-message from="uds:/tmp/cc-socks/1.sock" from-name="web" from-mode="prompting">\n${text}\n</cross-session-message>\n\nThis came from another Claude session.`,
  { isMeta: true, origin: { kind: "peer", name: "web" } });
const jsonl = (file, lines) => fs.writeFileSync(file, lines.map((l) => JSON.stringify(l) + "\n").join(""));

test("the user clears an agent's context: it writes down what is open and starts from that", () => {
  const { home, run, runIn, teamFile, read, state } = setup();
  run(teamFile("app", app));
  const status = (s) => fs.writeFileSync(path.join(home, "status"), s);
  const calls = () => fs.readFileSync(path.join(home, "calls"), "utf8").trim().split("\n").filter((c) => c.startsWith("agent prompt"));
  const start = (name, source, id) => runIn(JSON.stringify({ source, session_id: id }), {}, "--hook-start", "app", name);
  start("web", "startup", "s1");
  const before = JSON.parse(read("app", "web.session.json")).ts;

  status("working"); // at any time
  assert.strictEqual(run("--clear", "app", "web"), "");
  assert.match(calls()[0], /^agent prompt web \[herdr-team\] The user is clearing your context\. /);
  const command = `${self} --done app web --open "<summary>"`;
  assert.ok(calls()[0].includes(command), "the agent gets the command to run");
  assert.ok(JSON.parse(read("app", "web.settings.json")).permissions.allow.some((p) => command.startsWith(p.slice(5, -3))));

  const saved = runIn("", { CLAUDE_CODE_SESSION_ID: "s1" }, "--done", "app", "web", "--open", "CSV export: waiting for api");
  assert.match(saved, /End your turn now/); // the lead's too
  runIn("", { CLAUDE_CODE_SESSION_ID: "s9" }, "--done", "app", "api", "Added POST /exports");
  assert.match(run("--journal", "app"), /web · session s1 · not finished: the user cleared the session\nCSV export/);
  const lead = start("web", "clear", "s2");
  assert.ok(lead.includes("CSV export") && lead.includes("Added POST") && lead.includes("Your own latest entry above is work that is not finished"));
  // the graph: it still waits for what it was waiting for
  assert.deepStrictEqual(JSON.parse(read("app", "web.session.json")), { ts: before, cleared: true, sessions: ["s1", "s2"] });

  runIn("", { CLAUDE_CODE_SESSION_ID: "s9" }, "--done", "app", "api", "--open", "Half of the tests");
  assert.match(start("api", "clear", "s10"), /^Your work that is not finished, written down in an earlier session[^]*Half of the tests/);
  assert.ok(JSON.parse(read("app", "api.session.json")).ts > before);

  const fails = (...args) => {
    try {
      run("--clear", ...args);
    } catch (e) {
      return e.stderr.trim();
    }
  };
  status("idle");
  assert.strictEqual(fails("app", "web"), "its context is clean already");
  assert.match(fails("app", "nobody"), /no agent "nobody"/);
  status("");
  assert.strictEqual(fails("app", "worker"), "it is not running");
  assert.strictEqual(calls().length, 1);
  assert.ok(fs.existsSync(state("app", "journal.jsonl")));
});

test("the summary of a compacted session goes to the journal", () => {
  const { run, runIn, teamFile, read } = setup();
  run(teamFile("app", app));
  const hook = (input) => runIn(JSON.stringify({ session_id: "s1", trigger: "auto", ...input }), {}, "--hook-compact", "app", "web");
  assert.match(hook({ custom_instructions: null }), /^Begin the summary with a part for the team journal, between <journal> and <\/journal>: .* "path: what changed there and why"\.\n$/);
  assert.throws(() => read("app", "journal.jsonl"));

  const last = () => JSON.parse(read("app", "journal.jsonl").trim().split("\n").at(-1));
  assert.strictEqual(hook({ compact_summary: "<analysis><journal>a draft</journal></analysis>\n<summary><journal>\nCSV export: waiting for api\nNext: \"the button\"\n</journal>\n1. Primary request" }), "");
  const { ts, ...entry } = last();
  assert.ok(ts > 1e9);
  assert.deepStrictEqual(entry, { agent: "web", session: "s1", branch: "", dirty: false, text: 'CSV export: waiting for api\nNext: "the button"', open: "compacted" });
  assert.match(run("--journal", "app"), /web · session s1 · not finished: the context was compacted\nCSV export/);
  hook({ compact_summary: "No such part. " + "x".repeat(5000) }); // the summary itself, cut
  assert.ok(last().text.startsWith("No such part. xxx") && last().text.length === 3001);
  hook({ compact_summary: " " });
  assert.strictEqual(read("app", "journal.jsonl").trim().split("\n").length, 2);
});

test("an old session is read in short or by a word, and only if a journal knows it", () => {
  const { home, run, runIn, teamFile } = setup();
  run(teamFile("app", app));
  const projects = path.join(home, ".claude", "projects", "p");
  fs.mkdirSync(projects, { recursive: true });
  const talk = [
    said('\n\n<pasted_content id="ef1f">\n[from web] make exports\n</pasted_content id="ef1f">'), said("caveat", { isMeta: true }), said("inner", { isSidechain: true }),
    answer("A queue\nfits better. " + "x".repeat(400)), bash("t1", "npm test"), result("t1", "14 passed, queue ok"),
    bash("t2", "npm run lint"), result("t2", [{ type: "text", text: "no such script" }], true), peer("[from web] and\nimports"),
    { type: "assistant", timestamp: "2026-12-25T10:04:00Z", message: { content: [{ type: "tool_use", id: "t3", name: "SendMessage", input: { to: "web", summary: "s", message: "[from api] ok" } }] } },
  ];
  jsonl(path.join(projects, "s1.jsonl"), talk);
  jsonl(path.join(projects, "private.jsonl"), talk);
  runIn("", { CLAUDE_CODE_SESSION_ID: "s1" }, "--done", "app", "api", "exports");
  runIn("", { CLAUDE_CODE_SESSION_ID: "old" }, "--done", "app", "api", "long ago");
  assert.strictEqual(run("--session", "s1"), "10:00 user: [from web] make exports\n" +
    `10:01 agent: A queue fits better. ${"x".repeat(279)}…\n10:02 tool: Bash npm test\n10:02 tool: Bash npm run lint\n10:03 error: no such script\n10:00 user: [from web] and imports\n10:04 tool: SendMessage web: [from api] ok\n`);
  const queue = run("--session", "s1", "QUEUE");
  assert.ok(queue.includes("agent: A queue\nfits better.") && queue.includes("output: 14 passed, queue ok") && !queue.includes("lint"));
  assert.strictEqual(run("--session", "s1", "nothing"), "Nothing found.\n");
  assert.throws(() => run("--session", "private"), /not in any team journal/);
  assert.throws(() => run("--session", "../p/private"), /usage/);
  assert.throws(() => run("--session", "old"), /transcript of session old is gone/);
});

test("the session is cleared only when the turn ended with a recorded task", () => {
  const { home, run, runIn, teamFile, read, state } = setup();
  run(teamFile("app", app));
  const transcript = path.join(home, "t.jsonl");
  const cleared = (name, lines, input = {}, status = "idle") => {
    jsonl(transcript, lines);
    fs.writeFileSync(path.join(home, "status"), status);
    fs.rmSync(path.join(home, "calls"), { force: true });
    runIn(JSON.stringify({ transcript_path: transcript, ...input }), { HERDR_ENV: "1", HERDR_PANE_ID: "w1:p2" }, "--hook-stop", "app", name);
    const calls = fs.existsSync(path.join(home, "calls")) ? fs.readFileSync(path.join(home, "calls"), "utf8") : "";
    return calls.includes("agent prompt w1:p2 /clear");
  };
  const done = bash("d", `${self} --done app api "exports"`);
  const finished = [said("make exports"), bash("a", "npm test"), result("a", "ok"), done, result("d", "Saved"), answer("Done.")];
  assert.ok(cleared("api", finished));
  // Claude Code also logs each API request, with the turn's tool calls in it: they are not new commands
  const request = { type: "api-request-blob", message: { content: [{ type: "tool_use", id: "r", name: "REPL", input: { code: "x" } }, { type: "tool_use", id: "p", name: "Poll", input: {} }] } };
  assert.ok(cleared("api", [...finished.slice(0, 5), request, answer("Done.")]));
  assert.ok(cleared("api", finished, {}, "done")); // finished, the user has not looked yet
  assert.ok(!cleared("api", finished, {}, "working")); // the next message is already being worked on
  assert.ok(!cleared("api", finished, { background_tasks: [{ status: "running" }] }));
  assert.ok(!cleared("worker", finished)); // somebody else's --done
  assert.ok(!cleared("web", [...finished.slice(0, 3), bash("d", `${self} --done app web "x"`), result("d", "Saved")])); // the lead
  assert.ok(!cleared("api", finished.slice(0, 3))); // waits for an answer or just ended the turn
  assert.ok(!cleared("api", [...finished.slice(0, 4), result("d", "the summary is empty", true), answer("Hm.")]));
  assert.ok(!cleared("api", [...finished, said("one more thing"), answer("What?")]));
  assert.ok(!cleared("api", [...finished, { type: "attachment", attachment: { type: "queued_command", prompt: "late" } }, answer("Yes")]));
  assert.ok(!cleared("api", [...finished, peer("[from web] one more thing"), answer("What?")]));
  assert.ok(cleared("api", [...finished.slice(0, 3), said("Stop hook feedback: ...", { isMeta: true }), ...finished.slice(3)]));
  assert.ok(!cleared("api", [...finished, bash("b", "ls"), result("b", "")]));
  assert.ok(!cleared("api", []));
  // the user is writing to it: /clear would go into their text
  fs.mkdirSync(path.join(home, ".claude", "hooks"), { recursive: true });
  fs.copyFileSync(path.join(__dirname, "agent-graph.py"), path.join(home, ".claude", "hooks", "agent-graph.py"));
  fs.writeFileSync(path.join(home, "typing-w1:p2"), "half a sentence");
  assert.ok(!cleared("api", finished));
  fs.rmSync(path.join(home, "typing-w1:p2"));
  assert.ok(cleared("api", finished));

  // the user asked to clear it: the lead too, and whatever still runs in the background
  const open = (name) => [...finished.slice(0, 3), bash("d", `${self} --done app ${name} --open "stopped at the tests"`), result("d", "Saved"), answer("Ok.")];
  assert.ok(cleared("web", open("web")));
  assert.ok(cleared("api", open("api"), { background_tasks: [{ status: "running" }] }));
  assert.ok(!cleared("web", [...open("web"), said("one more thing"), answer("What?")]));

  // a turn in a cleared session uses it: the graph stops showing it as cleared
  runIn('{"source":"clear","session_id":"s1"}', {}, "--hook-start", "app", "api");
  cleared("api", [said("hi"), answer("hi")]);
  assert.strictEqual(JSON.parse(read("app", "api.session.json")).cleared, false);
  // cleared while the hook was waiting: not again
  fs.mkdirSync(path.join(home, "bin"));
  fs.writeFileSync(path.join(home, "bin", "sleep"), `#!/bin/sh\necho '{"cleared":true}' > '${state("app", "api.session.json")}'\n`, { mode: 0o755 });
  const { PATH } = process.env;
  process.env.PATH = path.join(home, "bin") + ":" + PATH;
  assert.ok(!cleared("api", finished));
  process.env.PATH = PATH;
  assert.ok(cleared("api", finished));
});

test("without a file: the team of this folder, its lead goes on with its latest conversation", () => {
  const { home, run, runIn, teamFile, state } = setup();
  for (const d of ["cards/web", "cards/bff", "other"]) fs.mkdirSync(path.join(home, d), { recursive: true });
  const here = (dir) => runIn("", { cwd: path.join(home, dir), HERDR_ENV: "1" });
  const status = (dir) => {
    try {
      here(dir);
    } catch (e) {
      return [e.status, e.stderr];
    }
  };
  assert.deepStrictEqual(status("cards")[0], 3); // no team is known here

  // a file named after the folder
  fs.writeFileSync(path.join(home, "cards", "cards.txt"), "cards ~/cards Cards: the lead\nweb ~/cards/web Frontend\nbff ~/cards/bff Backend for it\n");
  const out = here("cards");
  assert.match(lines(out).join("\n"), /^bff: agent_started .*\ncards: agent_started .*\nweb: agent_started .*$/);
  const calls = () => fs.readFileSync(path.join(home, "calls"), "utf8").trim().split("\n");
  // the lead is shown before the other tabs are made
  const focus = calls().indexOf("tab focus w1:t1");
  assert.ok(focus > 0 && focus < calls().findIndex((c) => c.startsWith("workspace create") && c.includes("/cards/web")));

  // the file is gone: the team is known by the folder of its lead; the lead resumes, the others start clean
  fs.rmSync(path.join(home, "cards", "cards.txt"));
  runIn('{"source":"startup","session_id":"s1"}', {}, "--hook-start", "cards", "cards");
  runIn('{"source":"startup","session_id":"s2"}', {}, "--hook-start", "cards", "web");
  fs.mkdirSync(path.join(home, ".claude", "projects", "p"), { recursive: true });
  for (const s of ["s1", "s2"]) fs.writeFileSync(path.join(home, ".claude", "projects", "p", s + ".jsonl"), "");
  fs.rmSync(path.join(home, "calls"));
  here("cards");
  const starts = calls().filter((c) => c.startsWith("agent start"));
  assert.deepStrictEqual(starts.map((c) => c.split(" -- ")[1].split(" ").slice(2, 4).join(" ")).sort(), [
    "--append-system-prompt-file " + state("cards", "bff.md"), "--append-system-prompt-file " + state("cards", "web.md"), "--resume s1",
  ]);
  assert.strictEqual(status("other")[0], 3);

  // no lead in this folder itself, but all the projects are in it
  fs.mkdirSync(path.join(home, "shop", "web"), { recursive: true });
  fs.mkdirSync(path.join(home, "shop", "api"), { recursive: true });
  run(teamFile("store", "shop-web ~/shop/web Frontend\nshop-api ~/shop/api API\n"));
  assert.match(here("shop"), /^shop-web: /m);
  run(teamFile("store2", "s2-web ~/shop/web Frontend\n"));
  assert.match(status("shop")[1], /several teams here[^]*store\nstore2/);
});

test("a lead that stops at a question of Claude Code: the graph and the other agents come up anyway", () => {
  const { home, runIn } = setup();
  fs.mkdirSync(path.join(home, ".claude", "hooks"), { recursive: true });
  fs.writeFileSync(path.join(home, ".claude", "hooks", "agent-graph.py"), "");
  fs.writeFileSync(path.join(home, "asks"), "");
  fs.mkdirSync(path.join(home, "duo"));
  fs.writeFileSync(path.join(home, "duo", "duo.txt"), "duo ~/duo Lead\nduo-web ~/duo/web Frontend\n");
  assert.match(runIn("", { cwd: path.join(home, "duo"), HERDR_ENV: "1" }), /^duo: timed out/m);
  const calls = fs.readFileSync(path.join(home, "calls"), "utf8");
  assert.match(calls, /^pane run w1:p9 python3 .*--team 'duo'$/m);
  assert.match(calls, /^agent start duo-web /m);
});

test("a job: a finished step is reported to the lead and starts the next one, the lead checks the whole at the end", () => {
  const { home, run, runIn, teamFile, read, state } = setup();
  run(teamFile("app", app));
  // the messages sent since the last look, as [to, text]
  const sent = () => {
    const file = path.join(home, "calls");
    const calls = fs.existsSync(file) ? fs.readFileSync(file, "utf8") : "";
    fs.rmSync(file, { force: true });
    return calls.split(/^(?=agent |api |pane |tab |workspace )/m).filter((c) => c.startsWith("agent prompt ")).map((c) => c.match(/^agent prompt (\S+) ([^]*)\n$/).slice(1));
  };
  const fails = (...args) => {
    try {
      run(...args);
    } catch (e) {
      return e.stderr;
    }
  };
  sent();
  assert.strictEqual(run("--jobs", "app"), "No jobs yet.\n");
  assert.match(fails("--job", "app", "api", "CSV", "web", "x"), /only the lead/);
  assert.match(fails("--job", "app", "web", "CSV", "api"), /usage/);
  assert.match(fails("--job", "app", "web", "CSV", "api", "x", "nobody", "y"), /no agent "nobody"/);
  assert.ok(!fs.existsSync(state("app", "jobs")));

  assert.match(run("--job", "app", "web", 'Export to "CSV"', "worker", "Build the file\nwith `all` $columns", "api", "Add POST /exports"), /^Job 1 is started/);
  let out = sent();
  assert.deepStrictEqual(out.map((m) => m[0]), ["worker"]); // api waits
  assert.ok(out[0][1].startsWith('[job 1, step 1 of 2] Export to "CSV"\n\nYour step, in the words of the lead:\nBuild the file\nwith `all` $columns\n'));
  assert.ok(out[0][1].endsWith(`${self} --done app worker --step 1 "<summary>"`));

  // only the agent whose turn it is moves the job, and only on purpose
  assert.match(fails("--done", "app", "worker", "Fixed a typo"), /not saved\. You have a step of job 1/);
  assert.match(fails("--done", "app", "api", "--step", "1", "early"), /no step for you now/);
  assert.match(fails("--done", "app", "worker", "--step", "1", " "), /summary is empty/);
  assert.throws(() => read("app", "journal.jsonl"));
  run("--done", "app", "worker", "--step", "none", "Fixed a typo");
  run("--done", "app", "worker", "--open", "Half of it");
  assert.deepStrictEqual(sent(), []);
  // cleared in the middle of the step: the new session knows it
  assert.match(runIn('{"source":"clear","session_id":"s2"}', {}, "--hook-start", "app", "worker"), /You have a step to finish[^]*Build the file[^]*Half of it/);

  assert.match(run("--done", "app", "worker", "--step", "1", "Job export-csv, file in /tmp"), /End your turn now/);
  out = sent();
  assert.deepStrictEqual(out.map((m) => m[0]), ["web", "api"]);
  assert.match(out[0][1], /^\[job 1, step 1 of 2 finished\] [^]*worker: Job export-csv, file in \/tmp[^]*"api" has its step now/);
  assert.match(out[1][1], /^\[job 1, step 2 of 2\] [^]*Add POST \/exports\n\nWhat was done before:\n- worker: Job export-csv, file in \/tmp\n/);
  assert.match(fails("--done", "app", "worker", "--step", "1", "again"), /no step for you now/);
  assert.match(run("--jobs", "app"), /^job 1: Export to "CSV"\n  ✓ worker: Build the file\n  ▶ api: Add POST \/exports\n  ○ web: check the whole job\n$/);
  const entry = JSON.parse(read("app", "journal.jsonl").trim().split("\n").at(-1));
  assert.strictEqual(entry.text, 'Job export-csv, file in /tmp\n(job 1, step 1 of 2: Export to "CSV")');
  assert.strictEqual(entry.open, undefined);

  run("--done", "app", "api", "--step", "1", "POST /exports");
  out = sent();
  assert.deepStrictEqual(out.map((m) => m[0]), ["web"]); // one message, not a report and the check
  assert.match(out[0][1], /^\[job 1, final check\] [^\n]*\n\nAll the steps are finished\. Check the result as a whole[^]*- worker: Job export-csv[^]*- api: POST \/exports[^]*--done app web --step 1/);
  assert.match(run("--done", "app", "web", "--step", "1", "Works"), /^Job 1 is finished\. Now tell the user the final result in one message: [^\n]*\nSaved to the team journal\.\n$/);
  assert.match(run("--jobs", "app"), /^job 1 · finished: /);
  run("--done", "app", "web", "Something else"); // no step to finish any more
  assert.deepStrictEqual(sent(), []);

  // the lead's own step: it reads it in the answer of the command and is not told to write to itself
  out = run("--job", "app", "web", "Two", "web", "Draw it", "api", "Serve it", "web", "Look at\nall of it");
  assert.match(out, /The next step is yours[^]*\[job 2, step 1 of 2\] Two\n\nYour step, in your own words:\nDraw it\n/);
  assert.ok(!out.includes("write to the lead") && out.includes("record it with the last command of the turn: the next step starts by itself."));
  assert.strictEqual(run("--done", "app", "web", "--step", "2", "Drawn"), "Saved to the team journal.\n");
  out = sent();
  assert.deepStrictEqual(out.map((m) => m[0]), ["api"]);
  assert.match(out[0][1], /in the words of the lead:\nServe it\n[^]*write to the lead "web" and wait\. When it is finished, don't hand it over/);
  // a last step of the lead and the check of the whole are one step, not two
  assert.match(run("--jobs", "app"), /\njob 2: Two\n  ✓ web: Draw it\n  ▶ api: Serve it\n  ○ web: Look at\n$/);
  run("--done", "app", "api", "--step", "2", "Served");
  out = sent();
  assert.deepStrictEqual(out.map((m) => m[0]), ["web"]);
  assert.match(out[0][1], /^\[job 2, final check\] Two\n\nYour step, in your own words:\nLook at\nall of it\n\nIt is the last one\. After it check the result as a whole[^]*- web: Drawn\n- api: Served\n/);
  assert.match(run("--done", "app", "web", "--step", "2", "Fine"), /^Job 2 is finished\./);
  assert.deepStrictEqual(sent(), []);
});

test("a job: an agent that can't take its step gets it after its turn; a stopped job goes no further", () => {
  const { home, run, runIn, teamFile, state } = setup();
  run(teamFile("app", app));
  const calls = () => fs.readFileSync(path.join(home, "calls"), "utf8");
  const turnEnds = () => {
    fs.rmSync(path.join(home, "calls"), { force: true });
    runIn("{}", { HERDR_ENV: "1", HERDR_PANE_ID: "w9:p1" }, "--hook-stop", "app", "api");
    return fs.existsSync(path.join(home, "calls")) ? calls() : "";
  };
  fs.writeFileSync(path.join(home, "blocked"), "api");
  assert.match(run("--job", "app", "web", "One", "api", "Do it", "worker", "Then this"), /"api" can't take a message now/);
  fs.writeFileSync(path.join(home, "blocked"), "w9:p1");
  turnEnds(); // still blocked: kept
  fs.rmSync(path.join(home, "blocked"));
  assert.match(turnEnds(), /^agent prompt w9:p1 \[job 1, step 1 of 2\] One\n/);
  assert.strictEqual(turnEnds(), ""); // once

  assert.strictEqual(run("--stop-job", "app", "1"), "Job 1 is stopped.\n");
  assert.match(calls(), /^agent prompt api \[job 1\] The job is stopped/m);
  assert.strictEqual(run("--stop-job", "app", "1"), "Job 1 is over already.\n");
  assert.throws(() => run("--done", "app", "api", "--step", "1", "Done"), /no step for you now/);
  run("--done", "app", "api", "Done"); // an ordinary task now
  assert.match(run("--jobs", "app"), /^job 1 · stopped: One\n  ○ api/);

  // stopped before the agent got its step: it never hears of it
  fs.writeFileSync(path.join(home, "blocked"), "api");
  run("--job", "app", "web", "Two", "api", "Do it");
  run("--stop-job", "app", "2");
  fs.rmSync(path.join(home, "blocked"));
  assert.strictEqual(turnEnds(), "");
  assert.throws(() => run("--stop-job", "app", "../1"), /usage/);
  assert.ok(fs.existsSync(state("app", "jobs", "2.json")));
});

test("nothing is typed into an agent's input box while the user is writing there", () => {
  const { home, run, runIn, teamFile, state } = setup();
  fs.mkdirSync(path.join(home, ".claude", "hooks"), { recursive: true });
  fs.copyFileSync(path.join(__dirname, "agent-graph.py"), path.join(home, ".claude", "hooks", "agent-graph.py"));
  run(teamFile("app", app));
  const writes = (who) => fs.writeFileSync(path.join(home, "typing-" + who), "half a sentence");
  const prompts = () => fs.readFileSync(path.join(home, "calls"), "utf8").split("\n").filter((c) => c.startsWith("agent prompt"));
  const send = (command) => runIn(JSON.stringify({ tool_input: { command } }), { HERDR_TEAM_TYPING_WAIT: "0" }, "--hook-send", "app", "web");

  // an agent's message waits until the user has sent theirs; here it can't wait, so it is refused
  assert.strictEqual(send('herdr agent prompt api "[from web] hi"'), ""); // the hint in an empty box is not the user's
  writes("api");
  const refused = JSON.parse(send("cd x && herdr agent prompt api \"$(cat <<'EOF'\n[from web] hi\nEOF\n)\"")).hookSpecificOutput;
  assert.strictEqual(refused.permissionDecision, "deny");
  assert.match(refused.permissionDecisionReason, /^Not sent: the user is writing to "api" in its pane/);
  assert.strictEqual(send('herdr agent prompt worker "[from web] hi"'), "");
  assert.strictEqual(send("git status"), "");

  // a message of a job is kept, also when the agent's turn ends meanwhile, and comes with the user's message
  assert.match(run("--job", "app", "web", "One", "api", "Do it"), /"api" can't take a message now/);
  writes("w9:p1");
  runIn("{}", { HERDR_ENV: "1", HERDR_PANE_ID: "w9:p1" }, "--hook-stop", "app", "api");
  assert.deepStrictEqual(prompts().filter((c) => / (api|w9:p1) /.test(c)), []);
  const came = runIn("{}", {}, "--hook-prompt", "app", "api");
  assert.match(came, /^Messages that came while nothing could be typed here\. They are not from the user/);
  assert.match(came, /\n\[job 1, step 1 of \d\] One\n/);
  assert.strictEqual(runIn("{}", {}, "--hook-prompt", "app", "api"), ""); // once
  assert.ok(!fs.existsSync(state("app", "api.pending.jsonl")));

  // nor is the user's own request to clear its context
  assert.throws(() => run("--clear", "app", "api"), /you have started a message in its pane/);
  assert.deepStrictEqual(prompts().filter((c) => c.includes("[herdr-team]")), []);

  // the user's text is gone without being sent: what waited goes in by itself
  run("--stop-job", "app", "1");
  assert.ok(fs.existsSync(state("app", "api.pending.jsonl")));
  for (const who of ["api", "w9:p1"]) fs.rmSync(path.join(home, "typing-" + who));
  for (let i = 0; i < 50 && !/\[job 1\] The job is stopped/.test(prompts().join("\n")); i++) execFileSync("sleep", ["0.2"]);
  assert.match(prompts().join("\n"), /^agent prompt (api|w9:p1) \[job 1\] The job is stopped/m);
});

test("nothing is typed into a question that Claude Code asks the user, also when Herdr calls the agent idle", () => {
  const { home, run, runIn, teamFile, state } = setup();
  fs.mkdirSync(path.join(home, ".claude", "hooks"), { recursive: true });
  fs.copyFileSync(path.join(__dirname, "agent-graph.py"), path.join(home, ".claude", "hooks", "agent-graph.py"));
  run(teamFile("app", app));
  const prompts = () => fs.readFileSync(path.join(home, "calls"), "utf8").split("\n").filter((c) => c.startsWith("agent prompt"));
  fs.writeFileSync(path.join(home, "asking-api"), "");
  const refused = JSON.parse(runIn(JSON.stringify({ tool_input: { command: 'herdr agent prompt api "[from web] hi"' } }),
    { HERDR_TEAM_TYPING_WAIT: "0" }, "--hook-send", "app", "web")).hookSpecificOutput;
  assert.strictEqual(refused.permissionDecision, "deny");
  assert.match(refused.permissionDecisionReason, /^Not sent: "api" is waiting for the user's decision/);
  assert.throws(() => run("--clear", "app", "api"), /it is waiting for your decision/);
  assert.match(run("--job", "app", "web", "One", "api", "Do it"), /"api" can't take a message now/);
  assert.deepStrictEqual(prompts(), []);
  // answered: what waited goes in by itself
  fs.rmSync(path.join(home, "asking-api"));
  for (let i = 0; i < 50 && !prompts().length; i++) execFileSync("sleep", ["0.2"]);
  assert.match(prompts().join("\n"), /^agent prompt api \[job 1, step 1 of \d\] One/);
  assert.ok(!fs.existsSync(state("app", "api.pending.jsonl")));

  // the user's comments from the git diff window: the same way
  assert.strictEqual(runIn("1. a.ts:2\nWhy?", {}, "--comments", "app", "api"), "");
  assert.match(prompts().at(-1), /^agent prompt api 1\. a\.ts:2/);
  fs.writeFileSync(path.join(home, "asking-api"), "");
  assert.match(runIn("2. b.ts:1", {}, "--comments", "app", "api"), /"api" can't take a message now/);
  assert.match(runIn("{}", {}, "--hook-prompt", "app", "api"), /except comments on your changes[^]*2\. b\.ts:1/);
  assert.throws(() => runIn("x", {}, "--comments", "app", "nobody"), /no agent "nobody"/);
});

// the team graph as install.sh puts it: it knows about open questions, usage limits and who waits for whom
const installGraph = (home) => {
  fs.mkdirSync(path.join(home, ".claude", "hooks"), { recursive: true });
  fs.copyFileSync(path.join(__dirname, "agent-graph.py"), path.join(home, ".claude", "hooks", "agent-graph.py"));
};
// what the fake herdr was asked for since the last look: the messages as [to, text], and the notifications
const asked = (home) => {
  const file = path.join(home, "calls");
  const calls = (fs.existsSync(file) ? fs.readFileSync(file, "utf8") : "").split(/^(?=agent |api |pane |tab |workspace |notification )/m);
  fs.rmSync(file, { force: true });
  return {
    sent: calls.filter((c) => c.startsWith("agent prompt ")).map((c) => c.match(/^agent prompt (\S+) ([^]*)\n$/).slice(1)),
    alerts: calls.filter((c) => c.startsWith("notification show ")).map((c) => c.trim()),
  };
};

test("an error that ends a turn: the lead is told; the user, if only they can help, if it is the lead, or the third time", () => {
  const { home, run, runIn, teamFile, read, state } = setup();
  run(teamFile("app", app));
  const fails = (name, error, text) => {
    asked(home);
    const said = { hook_event_name: "StopFailure", error, last_assistant_message: text };
    assert.strictEqual(runIn(JSON.stringify(said), {}, "--hook-error", "app", name), "");
    return asked(home);
  };
  const works = (name) => runIn("{}", {}, "--hook-stop", "app", name);

  // the same agent twice: the lead can tell it to go on
  for (let i = 0; i < 2; i++) {
    const { sent, alerts } = fails("api", "server_error", "API Error: 529\nOverloaded");
    assert.deepStrictEqual([sent.length, sent[0][0], alerts], [1, "web", []]);
    assert.match(sent[0][1], /^\[from api\] An automatic message[^]*"api" has stopped on an error[^\n]*: API Error: 529 Overloaded \(server_error\)\n\n[^]*write to "api" that it should go on/);
  }
  // the third time in a row it goes to the user, once; the lead hears of the serious problem
  const third = fails("api", "server_error", "API Error: 529 Overloaded");
  assert.match(third.alerts[0], /^notification show app: api needs your decision --body "api" has stopped on an error: API Error: 529 Overloaded \(server_error\) /);
  assert.deepStrictEqual(third.sent.map((m) => m[0]), ["web"]);
  assert.match(third.sent[0][1], /^\[from api\] Serious problem 1, [^]*third time in a row/);
  assert.deepStrictEqual(fails("api", "server_error", "API Error: 529 Overloaded"), { sent: [], alerts: [] });
  // a turn that ends well closes it and starts the count again
  works("api");
  assert.match(run("--problems", "app"), /^✓ 1 · [^]*by api: it works again/);
  assert.ok(!fs.existsSync(state("app", "api.error.json")));
  assert.match(fails("api", "server_error", "API Error: 500").sent[0][1], /An automatic message/);
  works("api");
  assert.strictEqual((run("--problems", "app").match(/^[✓⚠]/gm) || []).length, 1);

  // a login, an account: nobody but the user can help
  const login = fails("worker", "authentication_failed", "Please run /login · API Error: 401");
  assert.match(login.alerts[0], /worker needs your decision --body "worker" has stopped on an error: Please run \/login · API Error: 401 \(authentication_failed\)/);
  // nobody but the lead follows the team, so when it stops, the user is told
  const lead = fails("web", "server_error", "API Error: 500");
  assert.deepStrictEqual([lead.sent, lead.alerts.length], [[], 1]);
  assert.match(run("--problems", "app"), /⚠ 3 · [^]*It is the lead of the team/);
  assert.deepStrictEqual(fails("nobody", "server_error", "x"), { sent: [], alerts: [] });
  assert.deepStrictEqual(JSON.parse(read("app", "web.error.json")), { times: 1, problem: "3" });
});

test("messages: native: these agents write with SendMessage of Claude Code, which is allowed to teammates only", () => {
  const { home, run, runIn, teamFile, state, read } = setup();
  run(teamFile("ops", "boss ~/boss Ops coordinator\ndb ~/db Database\n"));
  const file = teamFile("app", "web ~/web Lead\n  messages: native\n  check: make web\napi ~/api API\n  check: make api\n  messages: native  \nworker ~/worker Jobs\n");
  run(file);
  assert.strictEqual(read("app", "team.tsv"), `web\t${home}/web\tLead\napi\t${home}/api\tAPI\nworker\t${home}/worker\tJobs\n`);
  assert.strictEqual(read("app", "checks.tsv"), "web\tmake web\napi\tmake api\n");
  const how = () => ["web", "api", "worker"].map((n) => {
    const rules = read("app", n + ".md");
    const native = rules.includes(`\nHow to message an agent: with the tool SendMessage. `) && rules.includes(`message: "[from ${n}] <text>"`);
    assert.strictEqual(rules.includes("with the Bash tool only:"), !native);
    assert.ok(rules.includes(`herdr agent prompt <name> "[from ${n}] <text>"`)); // the way back for the others
    return native;
  });
  assert.deepStrictEqual(how(), [true, true, false]);
  runIn("", { cwd: home }, path.join(home, "app.txt"));
  fs.mkdirSync(path.join(home, "web"));
  runIn("", { cwd: path.join(home, "web"), HERDR_ENV: "1" }); // from its folder, by team.tsv: it stays
  assert.deepStrictEqual(how(), [true, true, false]);

  fs.mkdirSync(path.join(home, ".claude", "sessions"), { recursive: true });
  fs.writeFileSync(path.join(home, ".claude", "sessions", "7.json"), '{"name":"web","messagingSocketPath":"/tmp/cc-socks/7.sock"}');
  const send = (name, to) => {
    const out = runIn(JSON.stringify({ tool_name: "SendMessage", tool_input: { to, message: "x" } }), {}, "--hook-send", "app", name);
    return out && JSON.parse(out).hookSpecificOutput.permissionDecision;
  };
  fs.writeFileSync(path.join(home, ".claude", "sessions", "6.json"), '{"name":"web"}'); // a session without an address
  // by name, with the mark of one of several sessions, and by the address in a message (/tmp is /private/tmp on macOS); also
  // from an agent without the line
  assert.deepStrictEqual(["web", "worker [3fa9c1]", "uds:/tmp/cc-socks/7.sock", "uds:/private/tmp/cc-socks/7.sock"].map((to) => send("api", to)),
    ["allow", "allow", "allow", "allow"]);
  assert.strictEqual(send("worker", "api"), "allow");
  // the lead of another team only by the lead; nobody else: Claude Code asks or decides itself
  assert.deepStrictEqual(["boss", "db", "stranger", "uds:/tmp/cc-socks/8.sock", "uds:", ""].map((to) => send("web", to)), ["allow", "", "", "", "", ""]);
  assert.strictEqual(send("api", "boss"), "");

  run(teamFile("app", "web ~/web Lead\napi ~/api API\nworker ~/worker Jobs\n"));
  assert.deepStrictEqual(how(), [false, false, false]);
  assert.ok(fs.existsSync(state("app", "messages.tsv")));
});

test("extensions: the user's own rules, permissions and plugins, for the whole team or one agent", () => {
  const { home, run, runIn, teamFile, state, read, allow } = setup();
  const put = (file, text) => {
    fs.mkdirSync(path.dirname(path.join(home, file)), { recursive: true });
    fs.writeFileSync(path.join(home, file), text);
  };
  put("extensions/style.md", "Write commit messages in Russian.");
  put("extensions/my logs/rules.md", "never found: names have no spaces");
  put(".config/herdr-team/extensions/style.md", "not this one: the folder of the team comes first");
  put(".config/herdr-team/extensions/logs/rules.md", "Read the log after each change.");
  put(".config/herdr-team/extensions/logs/permissions.json", '{"allow": ["Bash(tail:*)"], "deny": ["Bash(rm:*)"]}');
  put("extensions/tools/skills/deploy/SKILL.md", "---\nname: deploy\ndescription: d\n---\n");
  put("extensions/tools/permissions.json", '{"ask": ["Bash(git push:*)"]}');
  const file = teamFile("app", "use: style\nweb ~/web Frontend\n  use: logs, tools\n  check: make test\napi ~/api API\nworker ~/worker Jobs\n  use: style\n  use: logs\n");
  const env = { XDG_CONFIG_HOME: path.join(home, ".config") };
  const check = () => {
    assert.match(read("app", "web.md"), /from the extension "style".*follow these:\n\nWrite commit messages in Russian\.\n\nRules of the user, from the extension "logs".*\n\nRead the log after each change\.\n$/);
    assert.ok(read("app", "api.md").includes("in Russian.") && !read("app", "api.md").includes("Read the log"));
    assert.strictEqual(read("app", "worker.md").split("in Russian.").length, 2); // once, though it is named twice
    assert.strictEqual(read("app", "team.tsv").trim().split("\n").length, 3);
    const web = JSON.parse(read("app", "web.settings.json")).permissions;
    assert.deepStrictEqual([web.allow.at(-1), web.ask, web.deny], ["Bash(tail:*)", ["Bash(git push:*)"], ["Bash(rm:*)"]]);
    assert.deepStrictEqual(Object.keys(JSON.parse(read("app", "api.settings.json")).permissions), ["allow"]);
    const starts = fs.readFileSync(path.join(home, "calls"), "utf8").split("\n").filter((c) => c.startsWith("agent start"));
    // only what has something for Claude Code to load is a plugin
    assert.ok(starts.filter((c) => c.startsWith("agent start web")).every((c) => c.endsWith(`--plugin-dir ${state("app")}/lead-skills --plugin-dir ${home}/extensions/tools`)));
    assert.ok(starts.filter((c) => c.startsWith("agent start worker")).every((c) => !c.includes("--plugin-dir")));
    assert.ok(allow("app", "worker.settings.json").includes("Bash(tail:*)"));
  };
  runIn("", env, file);
  check();
  // without the file the team keeps its extensions, and their new text is read
  fs.renameSync(file, path.join(home, "app.old"));
  fs.mkdirSync(path.join(home, "web"));
  runIn("", { ...env, cwd: path.join(home, "web") });
  check();

  // a mistake stops the start, and what was written before stays
  const before = read("app", "web.md");
  const fails = (...args) => {
    try { runIn("", ...args); } catch (e) { return e.stderr; }
    assert.fail("it started");
  };
  assert.match(fails(env, teamFile("app", "web ~/web Frontend\n  use: lgos\n")), /no extension "lgos" in .*\/extensions, .*\/\.config\/herdr-team\/extensions\n$/);
  put("extensions/tools/permissions.json", '{"allow": "Bash(ls)"}');
  assert.match(fails(env, teamFile("app", "web ~/web Frontend\n  use: tools\n")), /tools\/permissions\.json has to be/);
  put("extensions/empty/rule.md", "a typo");
  assert.match(fails(env, teamFile("app", "web ~/web Frontend\n  use: empty\n")), /empty has no rules\.md/);
  fs.renameSync(path.join(home, "app.txt"), path.join(home, "app.old"));
  put("extensions/tools/permissions.json", "{}");
  fs.renameSync(path.join(home, "extensions/style.md"), path.join(home, "extensions/old.md"));
  assert.match(fails({ ...env, cwd: path.join(home, "web") }), /style\.md is gone/);
  assert.strictEqual(read("app", "web.md"), before);

  // no "use:" any more: nothing is left of them
  run(teamFile("app", "web ~/web Frontend\n"));
  assert.ok(!read("app", "web.md").includes("from the extension") && !allow("app", "web.settings.json").includes("Bash(tail:*)"));
});

test("a usage limit that ends a turn is only noted, until the agent's next prompt: Claude Code goes on by itself", () => {
  const { home, runIn, run, teamFile, state, read } = setup();
  installGraph(home);
  run(teamFile("app", app));
  asked(home);
  const limit = { error: "rate_limit", last_assistant_message: "You've hit your session limit · resets 3:45pm (UTC)" };
  runIn(JSON.stringify(limit), {}, "--hook-error", "app", "api");
  assert.strictEqual(JSON.parse(read("app", "api.limit.json")).text, "resets 3:45pm");
  assert.deepStrictEqual(asked(home), { sent: [], alerts: [] });
  runIn('{"prompt":"go on"}', {}, "--hook-prompt", "app", "api");
  assert.ok(!fs.existsSync(state("app", "api.limit.json")));
  // too many requests at the moment are an error like any other
  runIn(JSON.stringify({ error: "rate_limit", last_assistant_message: "API Error: Request rejected (429)" }), {}, "--hook-error", "app", "api");
  assert.match(asked(home).sent[0][1], /Request rejected \(429\) \(rate_limit\)/);
});

test("an agent that stops in the middle of its job step is asked about it once, then the lead is told", () => {
  const { home, run, runIn, teamFile, state } = setup();
  installGraph(home);
  run(teamFile("app", app));
  const prompt = (name, text) => runIn(JSON.stringify({ prompt: text }), {}, "--hook-prompt", "app", name);
  const stops = (name, more = {}) => {
    asked(home);
    const out = runIn(JSON.stringify({ stop_hook_active: false, last_assistant_message: "Which date\nformat?", ...more }), {}, "--hook-step", "app", name);
    return [out && JSON.parse(out), asked(home).sent];
  };
  const again = { stop_hook_active: true };
  const nothing = ["", []];
  prompt("api", "[from web] a question");
  assert.deepStrictEqual(stops("api"), nothing); // no job
  run("--job", "app", "web", 'Export to "CSV"', "api", "POST /exports", "worker", "Build the file");
  assert.deepStrictEqual(stops("worker"), nothing); // not its turn yet

  prompt("api", '\n\n<pasted_content id="ef1f">\n[job 1, step 1 of 2] Export to "CSV"\n</pasted_content id="ef1f">'); // a long text comes like this
  const [first, silent] = stops("api");
  assert.deepStrictEqual([first.decision, silent], ["block", []]);
  assert.match(first.reason, /^Your step of job 1 \(Export to "CSV"\) is not finished, and the next agent waits for it\./);
  assert.ok(first.reason.includes(`${self} --done app api --step 1 "<summary>"`) && first.reason.includes('"[from api, reply needed]"'));
  const [out, sent] = stops("api", again);
  assert.deepStrictEqual([out, sent.length, sent[0][0]], ["", 1, "web"]);
  assert.match(sent[0][1], /^\[job 1, step 1 of 2 is stuck\] Export to "CSV"\n\n"api" has ended its turn without finishing[^]*Its last words:\nWhich date\nformat\?\n[^]*The next step has not started\.[^]*--serious app web "/);
  assert.deepStrictEqual(stops("api"), nothing); // the lead knows

  // three times per step: the last time it says so
  for (const n of [2, 3]) {
    prompt("api", "[from web] ISO 8601, go on");
    assert.strictEqual(stops("api")[0].decision, "block");
    const text = stops("api", again)[1][0][1];
    assert.ok(text.includes(`It is time ${n} with this step.`));
    assert.strictEqual(text.includes("You are not told about it again"), n === 3);
  }
  prompt("api", "[from web] go on");
  assert.deepStrictEqual(stops("api", again), nothing);

  // the next step, and the reasons to stop that are known
  run("--done", "app", "api", "--step", "1", "Done");
  const mine = (text = "[job 1, step 2 of 2] Export") => prompt("worker", text);
  mine("Add a log line too"); // the user is there
  assert.deepStrictEqual(stops("worker"), nothing);
  mine();
  const logs = path.join(home, "state", "herdr-agent-graph");
  fs.mkdirSync(logs, { recursive: true });
  const line = (from, to, more) => JSON.stringify({ ts: Date.now() / 1000, from, to, text: "x", ...more }) + "\n";
  fs.writeFileSync(path.join(logs, "team-app.jsonl"), line("worker", "api", { ask: true }));
  assert.deepStrictEqual(stops("worker"), nothing); // it waits for api
  fs.appendFileSync(path.join(logs, "team-app.jsonl"), line("api", "worker"));
  assert.strictEqual(stops("worker")[0].decision, "block");
  // a command left running wakes it up: it is reminded of the step, the lead is not bothered
  assert.deepStrictEqual(stops("worker", { ...again, background_tasks: [{ id: "b1", status: "running" }] }), nothing);
  fs.writeFileSync(state("app", "worker.pending.jsonl"), '{"job":1,"text":"x"}\n'); // a message starts its next turn
  assert.deepStrictEqual(stops("worker"), nothing);
  fs.rmSync(state("app", "worker.pending.jsonl"));
  run("--serious", "app", "worker", "Needs a key"); // it waits for the user
  assert.deepStrictEqual(stops("worker"), nothing);
  run("--solved", "app", "worker", "1");

  // the lead's own step: there is nobody to tell but itself
  run("--done", "app", "worker", "--step", "1", "Done");
  prompt("web", '[job 1, final check] Export to "CSV"');
  assert.match(stops("web")[0].reason, /^The final check of job 1 \([^)]*\) is not finished\. [^]*settle it with the agent whose part it is/);
  assert.deepStrictEqual(stops("web", again), nothing);
  run("--stop-job", "app", "1");
  assert.deepStrictEqual(stops("web"), nothing);
});

test("a finished task is saved only if the check of the project passes, and it runs only when the files have changed", () => {
  const { home, run, teamFile, read, state } = setup();
  const git = (...args) => execFileSync("git", ["-C", path.join(home, "repo"), "-c", "user.name=t", "-c", "user.email=t@example.invalid", ...args], { encoding: "utf8" });
  const file = (name, text) => fs.writeFileSync(path.join(home, "repo", name), text);
  // the project is a folder of a repository; the check notes its runs outside of it and leaves a file of its own
  fs.mkdirSync(path.join(home, "repo", "api"), { recursive: true });
  git("init", "-q");
  file(".gitignore", "*.log\n");
  file("api/a.txt", "1");
  file("other.txt", "1");
  git("add", ".");
  git("commit", "-qm", "one");
  const check = 'echo x >> "$HOME/runs"; date +%N > made; grep -q broken a.txt && { echo "a.txt is broken" >&2; exit 3; }; true';
  run(teamFile("app", `web ~/web Lead\n  check: test ! -f ~/bad\napi ~/repo/api API\n  check: ${check}\nworker ~/worker Jobs\n`));
  const runs = () => (fs.existsSync(path.join(home, "runs")) ? fs.readFileSync(path.join(home, "runs"), "utf8").length / 2 : 0);
  const journal = () => (fs.existsSync(state("app", "journal.jsonl")) ? read("app", "journal.jsonl").trim().split("\n").map((l) => JSON.parse(l).text) : []);
  const done = (name, ...args) => {
    asked(home);
    try {
      return [run("--done", "app", name, ...args), "", asked(home).sent];
    } catch (e) {
      return ["", e.stderr, asked(home).sent];
    }
  };

  // passes: saved; the same files once more, also committed: no need to run it again; any change: it runs
  assert.match(done("api", "First")[0], /^Saved/);
  assert.match(done("api", "Second")[0], /^Saved/);
  git("add", ".");
  git("commit", "-qm", "two");
  assert.match(done("api", "Third")[0], /^Saved/);
  file("other.txt", "2"); // not in its folder
  file("api/x.log", "ignored by git");
  assert.match(done("api", "Fourth")[0], /^Saved/);
  assert.strictEqual(runs(), 1);
  file("api/new.txt", "x");
  const repo = () => [git("status", "--porcelain").replace(/.*api\/made\n/, ""), git("count-objects")];
  const before = repo();
  assert.match(done("api", "Fifth")[0], /^Saved/);
  assert.strictEqual(runs(), 2);
  assert.deepStrictEqual(repo(), before); // the repository is left alone

  // fails: not saved; not even as a failure of somebody else before it has been run on these files
  file("api/a.txt", "broken");
  assert.match(done("api", "--unchecked", "not mine", "Sixth")[1], /not saved\. The check has not failed on the files as they are now/);
  const [, failure, nobody] = done("api", "Sixth");
  assert.match(failure, /not saved, the check failed \(exit status 3\)[^]*a\.txt is broken\n[^]*fix the problem and run the same command again\.[^]*--unchecked "<the reason>"/);
  assert.deepStrictEqual(nobody, []);
  done("api", "Sixth");
  const [, third, told] = done("api", "Sixth");
  assert.match(third, /failed 3 times, so the lead is told/);
  assert.match(told[0][1], /^\[from api\] An automatic message[^]*The check of "api" has failed 3 times: [^]*a\.txt is broken\n[^]*write to "api" how to go on/);
  assert.ok(!journal().includes("Sixth"));
  // cleared by the user in the middle of it: no check
  assert.match(done("api", "--open", "Half of it")[0], /^Saved/);
  // its reason is recorded and the lead learns of it; the same files don't fail again
  const [saved, , report] = done("api", "--unchecked", "a.txt was broken before", "Sixth\nmore");
  assert.match(saved, /^Saved/);
  assert.strictEqual(journal().at(-1), "Sixth\nmore\n(saved although the check of the project fails: a.txt was broken before)");
  assert.strictEqual(report[0][0], "web");
  assert.match(report[0][1], /^\[from api\] An automatic message, a report: [^]*Its reason: a\.txt was broken before\nThe task: Sixth\n/);
  assert.match(done("api", "Seventh")[0], /^Saved/);
  assert.strictEqual(runs(), 5);

  // a step of a job can't go on without its check
  run("--job", "app", "web", "Job", "api", "Do it");
  assert.match(done("api", "--step", "1", "--unchecked", "not mine", "Eighth")[1], /not saved\. The next step builds on yours/);
  // the lead is checked too, there is nobody above it to tell; its folder is not in git: checked every time
  fs.mkdirSync(path.join(home, "web"));
  assert.match(done("web", "--step", "none", "Ninth")[0], /^Saved/);
  fs.writeFileSync(path.join(home, "bad"), "");
  done("web", "Tenth");
  done("web", "Tenth");
  const [, last, sent] = done("web", "Tenth");
  assert.match(last, /It has failed 3 times\. If you don't know how to fix it, it is a serious problem: [^\n]*--serious app web/);
  assert.deepStrictEqual(sent, []);
  assert.match(done("web", "--unchecked", "the file is yours", "Tenth")[0], /^Saved/);
  assert.match(done("worker", "No check")[0], /^Saved/);
});

test("a job goes on only after the check of the project passes; after three failures the lead is told", () => {
  const { home, run, runIn, teamFile, read, state } = setup();
  const dir = (name, scripts, lock) => {
    fs.mkdirSync(path.join(home, name), { recursive: true });
    if (scripts) fs.writeFileSync(path.join(home, name, "package.json"), JSON.stringify({ scripts }));
    if (lock) fs.writeFileSync(path.join(home, name, lock), "");
  };
  dir("web", { test: 'echo "Error: no test specified" && exit 1', build: "vite build" }, "pnpm-lock.yaml");
  dir("api", { test: "jest" });
  dir("worker");
  const file = teamFile("app", "web ~/web Lead\n# comment\napi ~/api API\n\tcheck: echo \"ci=$CI in $(basename \"$PWD\")\"; test -f ok || { echo broken >&2; exit 3; }\nworker ~/worker Jobs\n");
  run(file);
  assert.strictEqual(read("app", "team.tsv"), `web\t${home}/web\tLead\napi\t${home}/api\tAPI\nworker\t${home}/worker\tJobs\n`);
  runIn("", { cwd: path.join(home, "web"), HERDR_ENV: "1" }); // started from its folder, by team.tsv: the check stays
  assert.match(read("app", "checks.tsv"), /^api\techo "ci=[^\n]*\n$/);

  const prompts = () => {
    const calls = fs.existsSync(path.join(home, "calls")) ? fs.readFileSync(path.join(home, "calls"), "utf8") : "";
    fs.rmSync(path.join(home, "calls"), { force: true });
    return calls.split(/^(?=agent |api |pane |tab |workspace )/m).filter((c) => c.startsWith("agent prompt "));
  };
  const done = (name) => {
    try {
      run("--done", "app", name, "--step", "1", "Ready");
      return "";
    } catch (e) {
      return e.stderr;
    }
  };
  prompts();
  run("--job", "app", "web", "Export", "api", "Endpoint", "worker", "Task");
  assert.match(prompts()[0], /timeout of 600000: echo "ci=/);
  const failure = done("api");
  assert.match(failure, /not saved, the check failed \(exit status 3\)[^]*ci=true in api\nbroken\n[^]*fix the problem and run the same command again/);
  done("api");
  assert.deepStrictEqual(prompts(), []); // nobody else is bothered, the next one waits
  assert.match(done("api"), /failed 3 times, so the lead is told/);
  const told = prompts();
  assert.strictEqual(told.length, 1);
  assert.match(told[0], /^agent prompt web \[job 1, step 1 of 2 is stuck\] Export\n[^]*broken[^]*The next step has not started[^]*--serious app web "/);
  assert.throws(() => read("app", "journal.jsonl"));

  fs.writeFileSync(path.join(home, "api", "ok"), "");
  assert.strictEqual(done("api"), "");
  const next = prompts();
  assert.deepStrictEqual(next.map((c) => c.split(" ")[2]), ["web", "worker"]);
  assert.ok(!next[1].includes("runs the check")); // no package.json, no check: line
  assert.strictEqual(done("worker"), "");
  assert.match(prompts()[0], /final check[^]*timeout of 600000: pnpm run build\n/); // the test script of npm init is not a test
  // no line in the file any more: package.json again; none: no check at all
  run(teamFile("app", "web ~/web Lead\n check: none\napi ~/api API\nworker ~/worker Jobs\n"));
  assert.strictEqual(done("web"), "");
  prompts();
  run("--job", "app", "web", "Two", "api", "Endpoint");
  assert.match(prompts()[0], /timeout of 600000: npm run test\n/);
  assert.ok(fs.existsSync(state("app", "api.check.log")));
});

test("a serious problem reaches the user and the lead, and stays open until it is solved", () => {
  const { home, run, runIn, teamFile } = setup();
  run(teamFile("app", app));
  const calls = () => {
    const file = path.join(home, "calls");
    const text = fs.existsSync(file) ? fs.readFileSync(file, "utf8") : "";
    fs.rmSync(file, { force: true });
    return text;
  };
  const start = (name) => runIn('{"source":"clear","session_id":"s"}', {}, "--hook-start", "app", name);
  calls();
  assert.strictEqual(run("--problems", "app"), "No serious problems.\n");
  const text = "The `key` is in git\nRevoke it?";
  assert.match(run("--serious", "app", "api", text), /^Serious problem 1 is in the team graph, and Herdr has alerted the user\.\n[^]*--solved app api 1 "<how>"\n$/);
  let out = calls();
  assert.match(out, /^notification show app: api needs your decision --body The `key` is in git --sound request\n/);
  assert.match(out, /\nagent prompt web \[from api\] Serious problem 1, the user is alerted already[^]*Revoke it\?\n$/);
  assert.match(run("--serious", "app", "api", text), /This is serious problem 1 already/); // once
  assert.strictEqual(calls(), "");

  // the lead's own: nobody else to tell; an older herdr has no notifications
  fs.writeFileSync(path.join(home, "old"), "");
  assert.match(run("--serious", "app", "web", "Needs a paid plan"), /problem 2 is in the team graph, but Herdr has not alerted the user \(no answer\)/);
  assert.ok(!calls().includes("agent prompt"));

  // a new session and a finished task remember it: an agent its own, the lead all of them
  assert.match(start("api"), /^Serious problem 1 of "api" still waits for the user: The `key` is in git\n/);
  assert.match(start("web"), /problem 1 of "api"[^]*problem 2 of "web"/);
  assert.strictEqual(start("worker"), "");
  assert.match(run("--done", "app", "api", "Removed the key"), /problem 1 of "api" still waits[^]*End your turn now/);

  assert.throws(() => run("--solved", "app", "worker", "1"), /not yours/);
  assert.throws(() => run("--solved", "app", "web", "../1"), /usage/);
  assert.throws(() => run("--solved", "app", "web", "7"), /no serious problem 7/);
  assert.strictEqual(run("--solved", "app", "web", "1", "revoked"), "Serious problem 1 is solved.\n");
  assert.strictEqual(run("--solved", "app", "api", "1"), "Serious problem 1 is solved already.\n");
  assert.match(run("--problems", "app"), /^✓ 1 · [^\n]* · api\nThe `key` is in git\nRevoke it\?\nSolved [^\n]* by web: revoked\n\n⚠ 2 · [^\n]* · web\nNeeds a paid plan\n\n$/);
  // right after another one Herdr shows nothing for a moment: tried again, and never called an alert when it was not
  fs.rmSync(path.join(home, "old"));
  calls();
  const toast = (why) => fs.writeFileSync(path.join(home, "toast"), why);
  const shows = () => calls().match(/^notification show/gm).length;
  toast("rate_limited");
  assert.match(run("--serious", "app", "web", "Third"), /problem 3 is in the team graph, and Herdr has alerted the user/);
  assert.strictEqual(shows(), 2);
  fs.writeFileSync(path.join(home, "always"), "");
  toast("rate_limited");
  assert.match(run("--serious", "app", "web", "Fourth"), /problem 4 is in the team graph, but Herdr has not alerted the user \(rate_limited\)/);
  assert.strictEqual(shows(), 3);
  toast("disabled");
  assert.match(run("--serious", "app", "web", "Fifth"), /\(disabled\)/);
  assert.strictEqual(shows(), 1);
  run("--serious", "app", "api", "Sixth");
  assert.match(calls(), /agent prompt web \[from api\] Serious problem 6, it is in the team graph, but Herdr has not alerted the user/);
  assert.throws(() => run("--serious", "app", "nobody", "x"), /no agent "nobody"/);
  assert.throws(() => run("--serious", "app", "api", " "), /usage/);
});
