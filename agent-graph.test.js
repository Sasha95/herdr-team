const test = require("node:test");
const assert = require("node:assert");
const { execFileSync } = require("node:child_process");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const snapshot = {
  result: {
    snapshot: {
      workspaces: [
        { workspace_id: "w1", label: "demo" },
        { workspace_id: "w2", label: "research" },
      ],
      agents: [
        { pane_id: "w1:p1", workspace_id: "w1", name: "lead" },
        { pane_id: "w1:p2", workspace_id: "w1", name: "helper" },
        { pane_id: "w2:p1", workspace_id: "w2" },
      ],
    },
  },
};

// agent-graph.sh against a fake herdr that serves `snapshot` and records report-metadata calls
function setup() {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "agent-graph-"));
  fs.writeFileSync(path.join(dir, "snap.json"), JSON.stringify(snapshot));
  const fake = path.join(dir, "herdr");
  fs.writeFileSync(
    fake,
    `#!/bin/sh
case "$1 $2" in
  "api snapshot") cat '${dir}/snap.json' ;;
  "pane report-metadata") shift 2; (IFS='|'; printf '%s\\n' "$*") >> '${dir}/calls' ;;
esac
`,
    { mode: 0o755 },
  );
  const hook = (pane, payload, env = {}) =>
    execFileSync("sh", [path.join(__dirname, "agent-graph.sh")], {
      input: JSON.stringify(payload),
      env: { ...process.env, HERDR_ENV: "1", HERDR_PANE_ID: pane, HERDR_BIN_PATH: fake, XDG_STATE_HOME: dir, ...env },
    });
  const bash = (pane, command, env) => hook(pane, { hook_event_name: "PreToolUse", tool_input: { command } }, env);
  // recorded calls as { pane, token: value }
  const calls = () => {
    const f = path.join(dir, "calls");
    if (!fs.existsSync(f)) return [];
    return fs.readFileSync(f, "utf8").trim().split("\n").map((line) => {
      const [pane, ...args] = line.split("|");
      assert.deepStrictEqual(args.slice(0, 4), ["--source", "agent-graph", "--ttl-ms", "3600000"]);
      const tokens = { pane };
      for (let i = 4; i < args.length; i += 2) {
        assert.strictEqual(args[i], "--token");
        const [name, ...value] = args[i + 1].split("=");
        tokens[name] = value.join("=");
      }
      return tokens;
    });
  };
  return { dir, hook, bash, calls };
}

test("herdr calls show as calls_out on the caller and calls_in on the agent reached", () => {
  const { bash, calls } = setup();
  bash("w1:p1", 'herdr agent prompt helper "hi" --wait && "$HERDR_BIN_PATH" pane read w2:p1');
  bash("w1:p1", "herdr pane read w9:p9; herdr pane read w1:p1"); // a pane without an agent; its own pane is skipped
  bash("w2:p1", "herdr agent prompt 'helper' ok");
  bash("w1:p1", "ls; herdr agent list; herdr agent prompt --help"); // no calls, no reports
  bash("w1:p1", "herdr agent prompt helper hi", { HERDR_ENV: "" }); // outside Herdr: nothing
  assert.deepStrictEqual(calls(), [
    { pane: "w1:p1", calls_out: "→ helper", calls_in: "" },
    { pane: "w1:p2", calls_out: "", calls_in: "← lead" },
    { pane: "w1:p1", calls_out: "→ research, helper", calls_in: "" },
    { pane: "w2:p1", calls_out: "", calls_in: "← lead" },
    { pane: "w1:p1", calls_out: "→ w9:p9, research, helper", calls_in: "" },
    { pane: "w2:p1", calls_out: "→ helper", calls_in: "← lead" },
    { pane: "w1:p2", calls_out: "", calls_in: "← research, lead" },
  ]);
});

test("a repeated call moves to the front, calls older than an hour drop off", () => {
  const { dir, bash, calls } = setup();
  const now = Math.floor(Date.now() / 1000);
  fs.mkdirSync(path.join(dir, "herdr-agent-graph"));
  fs.writeFileSync(path.join(dir, "herdr-agent-graph", "calls-w1:p1"), `${now - 4000} out ghost\n${now - 1000} out helper\n`);
  bash("w1:p1", "herdr pane read w2:p1");
  bash("w1:p1", "herdr agent prompt helper again");
  assert.deepStrictEqual(calls().filter((c) => c.pane === "w1:p1").map((c) => c.calls_out), [
    "→ research, helper",
    "→ helper, research",
  ]);
});

test("subagents shows the running subagents until they stop", () => {
  const { hook, calls } = setup();
  const sub = (event, id, type) => hook("w1:p1", { hook_event_name: event, agent_id: id, agent_type: type });
  sub("SubagentStart", "a1", "Explore");
  sub("SubagentStart", "a2", "Explore");
  sub("SubagentStart", "a3", "Plan");
  sub("SubagentStop", "a2", "Explore");
  sub("SubagentStop", "h1", ""); // internal helper: ignored
  sub("SubagentStop", "a1", "Explore");
  sub("SubagentStop", "a3", "Plan");
  assert.deepStrictEqual(calls().map((c) => c.subagents), [
    "◐ Explore",
    "◐ Explore ×2",
    "◐ Explore ×2, Plan",
    "◐ Explore, Plan",
    "◐ Plan",
    "",
  ]);
});

// teams as herdr-team leaves them: one <name>.md per teammate
function teams(dir, layout) {
  for (const [team, names] of Object.entries(layout)) {
    fs.mkdirSync(path.join(dir, "herdr-team", team), { recursive: true });
    for (const n of names) fs.writeFileSync(path.join(dir, "herdr-team", team, n + ".md"), "");
  }
}
const log = (dir, team) => {
  const f = path.join(dir, "herdr-agent-graph", `team-${team}.jsonl`);
  if (!fs.existsSync(f)) return [];
  return fs.readFileSync(f, "utf8").trim().split("\n").map((l) => {
    const { ts, ...e } = JSON.parse(l);
    assert.ok(ts > 0);
    return e;
  });
};

test("messages between teammates go to the team log for the graph, without the [from X] prefix", () => {
  const { dir, bash } = setup();
  teams(dir, { demo: ["lead", "helper"] });
  bash("w1:p1", "herdr agent prompt helper '[from lead] it'\\''s line one\nline two' --wait");
  bash("w2:p1", "herdr agent prompt helper hi"); // an agent outside any team: not logged
  bash("w1:p1", "herdr pane read w1:p2"); // not a message
  assert.deepStrictEqual(log(dir, "demo"), [
    { from: "lead", to: "helper", from_team: "demo", to_team: "demo", text: "it's line one\nline two" },
  ]);
});

test("a message to another team goes to the logs of both teams", () => {
  const { dir, bash } = setup();
  teams(dir, { app: ["lead"], ops: ["helper"] });
  bash("w1:p1", 'herdr agent prompt helper "[from lead] need a database"');
  const e = { from: "lead", to: "helper", from_team: "app", to_team: "ops", text: "need a database" };
  assert.deepStrictEqual(log(dir, "app"), [e]);
  assert.deepStrictEqual(log(dir, "ops"), [e]);
});

test("a message sent with Claude Code's SendMessage is a link and is logged like the others", () => {
  const { dir, hook, calls } = setup();
  teams(dir, { demo: ["lead", "helper"] });
  // the address in a message that is being answered: Claude Code notes for every session its name and its socket
  fs.mkdirSync(path.join(dir, "claude", "sessions"), { recursive: true });
  const session = (pid, name) => fs.writeFileSync(path.join(dir, "claude", "sessions", pid + ".json"), JSON.stringify({ pid, name, messagingSocketPath: `/tmp/cc-socks/${pid}.sock` }));
  session(11, "other");
  session(12, "helper");
  const send = (tool_input) => hook("w1:p1", { hook_event_name: "PreToolUse", tool_name: "SendMessage", tool_input }, { CLAUDE_CONFIG_DIR: path.join(dir, "claude") });
  send({ to: "helper", message: "[from lead, reply needed] which\nfield?", summary: "a question" });
  send({ to: "uds:/private/tmp/cc-socks/12.sock", message: "[from lead] thanks to `you`" });
  send({ to: "helper [3fa9c1]", message: "[from lead] again" });
  send({ to: "helper", message: "", notify_when_idle: true }); // no message
  send({ to: "uds:/tmp/cc-socks/99.sock", message: "nobody knows who that is" });
  const e = { from: "lead", to: "helper", from_team: "demo", to_team: "demo" };
  assert.deepStrictEqual(log(dir, "demo"), [
    { ...e, text: "which\nfield?", ask: true },
    { ...e, text: "thanks to `you`" },
    { ...e, text: "again" },
  ]);
  assert.deepStrictEqual(calls().slice(0, 2), [
    { pane: "w1:p1", calls_out: "→ helper", calls_in: "" },
    { pane: "w1:p2", calls_out: "", calls_in: "← lead" },
  ]);
});

test("the graph: parser, team log, team nodes and frames at several sizes", () => {
  assert.strictEqual(execFileSync("python3", [path.join(__dirname, "agent-graph.py"), "selftest"], { encoding: "utf8" }), "ok\n");
});
