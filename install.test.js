const test = require("node:test");
const assert = require("node:assert");
const { execFileSync } = require("node:child_process");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const rows = `
[ui.sidebar.agents]
rows = [
  ["state_icon", "machine", "workspace", "tab", "pane"],
  ["agent"],
  ["$branch", "$ctx"],
  ["$subagents"],
  ["$calls_out", "$calls_in"],
]
`;

// install.sh in a throwaway HOME, against a fake herdr whose `config check` passes unless CHECK_FAILS is set
function setup(settings, config) {
  const home = fs.mkdtempSync(path.join(os.tmpdir(), "herdr-team-install-"));
  const fake = path.join(home, "herdr");
  fs.writeFileSync(
    fake,
    `#!/bin/sh
printf '%s\\n' "$*" >> '${home}/calls'
[ "$1 $2" = "config check" ] && [ -n "$CHECK_FAILS" ] && exit 1
exit 0
`,
    { mode: 0o755 },
  );
  fs.mkdirSync(path.join(home, ".claude"));
  fs.writeFileSync(path.join(home, ".claude", "settings.json"), JSON.stringify(settings));
  fs.mkdirSync(path.join(home, ".config", "herdr"), { recursive: true });
  fs.writeFileSync(path.join(home, ".config", "herdr", "config.toml"), config);
  const install = (env = {}) =>
    execFileSync("sh", [path.join(__dirname, "install.sh")], {
      env: { ...process.env, HOME: home, XDG_CONFIG_HOME: path.join(home, ".config"), HERDR_BIN_PATH: fake, ...env },
      encoding: "utf8",
      stdio: ["ignore", "pipe", "pipe"],
    });
  const read = (...p) => fs.readFileSync(path.join(home, ...p), "utf8");
  return { home, install, read };
}

test("installs the hook, its settings entries and the sidebar rows once, keeping what is there", () => {
  const other = { matcher: "Edit", hooks: [{ type: "command", command: "other" }] };
  const { home, install, read } = setup({ model: "opus", hooks: { PreToolUse: [other] } }, "onboarding = false\n");
  install();
  const again = install();

  for (const f of ["agent-graph.sh", "agent-graph.py", "team-schedule.py"]) {
    assert.strictEqual(read(".claude", "hooks", f), fs.readFileSync(path.join(__dirname, f), "utf8"));
  }
  const hook = [{ type: "command", command: `sh '${home}/.claude/hooks/agent-graph.sh'`, timeout: 5 }];
  assert.deepStrictEqual(JSON.parse(read(".claude", "settings.json")), {
    model: "opus",
    hooks: { PreToolUse: [other, { matcher: "Bash", hooks: hook }, { matcher: "SendMessage", hooks: hook }], SubagentStart: [{ hooks: hook }], SubagentStop: [{ hooks: hook }] },
  });
  assert.strictEqual(read(".config", "herdr", "config.toml"), "onboarding = false\n" + rows);
  assert.match(again, /hook already registered/);
  assert.match(again, /sidebar rows already configured/);
  const link = `plugin link ${path.join(__dirname, "diff-window")}`;
  assert.deepStrictEqual(read("calls").trim().split("\n"), ["config check", "server reload-config", link, "server reload-config", link]);
  assert.match(again, /diff window: linked/);
});

test("an installation from before SendMessage gets just that entry", () => {
  const hook = [{ type: "command", command: "sh '/old/.claude/hooks/agent-graph.sh'", timeout: 5 }];
  const old = { PreToolUse: [{ matcher: "Bash", hooks: hook }], SubagentStart: [{ hooks: hook }], SubagentStop: [{ hooks: hook }] };
  const { install, read } = setup({ hooks: old }, "");
  install();
  const { hooks } = JSON.parse(read(".claude", "settings.json"));
  assert.deepStrictEqual({ ...hooks, PreToolUse: hooks.PreToolUse.slice(0, 1) }, old);
  assert.deepStrictEqual(hooks.PreToolUse.map((e) => e.matcher), ["Bash", "SendMessage"]);
});

test("a config herdr rejects is put back as it was", () => {
  const { install, read } = setup({}, "theme = 1\n");
  install({ CHECK_FAILS: "1" });
  assert.strictEqual(read(".config", "herdr", "config.toml"), "theme = 1\n");
  assert.ok(JSON.parse(read(".claude", "settings.json")).hooks.SubagentStart);
});
