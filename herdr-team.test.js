const test = require("node:test");
const assert = require("node:assert");
const { execFileSync } = require("node:child_process");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const self = path.join(__dirname, "herdr-team");

// a throwaway HOME with a fake herdr: "bff" already runs; the first agent start finds the new shell busy;
// the team workspace appears once created; a split gives pane w1:p9
function setup() {
  const home = fs.mkdtempSync(path.join(os.tmpdir(), "herdr-team-"));
  const fake = path.join(home, "herdr");
  fs.writeFileSync(
    fake,
    `#!/bin/sh
printf '%s\\n' "$*" >> '${home}/calls'
case "$1 $2" in
  "api snapshot") echo '{"result":{"snapshot":{"agents":[{"name":"bff","pane_id":"w9:p1"}]}}}' ;;
  "workspace list")
    if [ -f '${home}/space' ]; then echo '{"result":{"workspaces":[{"workspace_id":"w0","label":"web"},{"workspace_id":"w1","label":"shop"}]}}'
    else echo '{"result":{"workspaces":[{"workspace_id":"w0","label":"web"}]}}'; fi ;;
  "workspace create") touch '${home}/space'; echo '{"result":{"root_pane":{"pane_id":"w1:p1"},"tab":{"tab_id":"w1:t1"}}}' ;;
  "tab create") echo '{"result":{"root_pane":{"pane_id":"w1:p2"}}}' ;;
  "pane split") echo '{"result":{"pane":{"pane_id":"w1:p9"}}}' ;;
  "agent start")
    if [ -f '${home}/busy' ]; then echo '{"result":{"type":"agent_started"}}'
    else touch '${home}/busy'; echo '{"error":{"code":"agent_pane_busy"}}'; fi ;;
esac
`,
    { mode: 0o755 },
  );
  const run = (...args) =>
    execFileSync("sh", [self, ...args], {
      env: { ...process.env, HOME: home, XDG_STATE_HOME: path.join(home, "state"), HERDR_BIN_PATH: fake },
      encoding: "utf8",
    });
  const teamFile = (name, text) => {
    fs.writeFileSync(path.join(home, name + ".txt"), text);
    return path.join(home, name + ".txt");
  };
  const state = (...p) => path.join(home, "state", "herdr-team", ...p);
  const read = (...p) => fs.readFileSync(state(...p), "utf8");
  const allow = (...p) => JSON.parse(read(...p)).permissions.allow;
  return { home, run, teamFile, state, read, allow };
}

const shop = "# name path role\nweb  ~/web   Next.js frontend: pages,  components\n\nbff  ~/bff   Node.js BFF\norders ~/orders Orders service\n";
const may = (...names) => names.flatMap((n) => [`Bash(herdr agent prompt ${n}:*)`, `Bash(herdr agent wait ${n}:*)`]);

test("starts missing teammates with team rules, leaves running ones alone, opens the graph by the lead", () => {
  const { home, run, teamFile, state, read, allow } = setup();
  fs.mkdirSync(path.join(home, ".claude", "hooks"), { recursive: true });
  fs.writeFileSync(path.join(home, ".claude", "hooks", "agent-graph.py"), "");
  const out = run(teamFile("shop", shop));

  const rules = state("shop");
  const start = (name, pane) =>
    `agent start ${name} --kind claude --pane ${pane} -- --append-system-prompt-file ${rules}/${name}.md --settings ${rules}/${name}.settings.json`;
  assert.strictEqual(out, `web: agent_started (w1:p1, ${home}/web)\nbff: уже запущен\norders: agent_started (w1:p2, ${home}/orders)\n`);
  assert.deepStrictEqual(fs.readFileSync(path.join(home, "calls"), "utf8").trim().split("\n"), [
    "api snapshot",
    "workspace list",
    `workspace create --cwd ${home}/web --label shop --no-focus`,
    "tab rename w1:t1 web",
    "pane rename w1:p1 web",
    start("web", "w1:p1"),
    start("web", "w1:p1"),
    "pane split --pane w1:p1 --direction right --no-focus",
    `pane run w1:p9 python3 '${home}/.claude/hooks/agent-graph.py' --team 'shop'`,
    "api snapshot",
    "api snapshot",
    "workspace list",
    `tab create --workspace w1 --cwd ${home}/orders --label orders --no-focus`,
    "pane rename w1:p2 orders",
    start("orders", "w1:p2"),
  ]);
  // every teammate may message and wait for each of the others; the lead (first line) may also list the teams
  assert.deepStrictEqual(allow("shop", "web.settings.json"), [...may("bff", "orders"), `Bash(${self} --teams)`]);
  assert.deepStrictEqual(allow("shop", "orders.settings.json"), may("web", "bff"));
  // the graph's status line reports branch and context use of every teammate
  const statusLine = { type: "command", command: `python3 '${home}/.claude/hooks/agent-graph.py' statusline` };
  assert.deepStrictEqual(JSON.parse(read("shop", "orders.settings.json")).statusLine, statusLine);
  assert.deepStrictEqual(JSON.parse(read("shop", "web.settings.json")).statusLine, statusLine);
  assert.strictEqual(read("shop", "team.tsv"), `web\t${home}/web\tNext.js frontend: pages, components\nbff\t${home}/bff\tNode.js BFF\norders\t${home}/orders\tOrders service\n`);
  const web = read("shop", "web.md");
  assert.ok(web.startsWith(`Ты — агент «web» в команде агентов Herdr «shop». Твой проект: ${home}/web — Next.js frontend: pages, components.\n`));
  assert.ok(web.includes(`\n- «bff»: ${home}/bff — Node.js BFF\n- «orders»: ${home}/orders — Orders service\n\nПравила команды:`));
  assert.ok(!web.includes("- «web»"));
  assert.ok(web.includes('herdr agent prompt <имя> "[от web] <текст>"'));
  assert.ok(web.includes("\n6. Ты — lead команды «shop»: только ты общаешься с другими командами Herdr."));
  assert.ok(web.includes(`\nДругие команды Herdr (свежий список: ${self} --teams):\nпока нет\n`));
  const orders = read("shop", "orders.md");
  assert.ok(orders.includes(`- «web»: ${home}/web — Next.js frontend: pages, components\n- «bff»: ${home}/bff — Node.js BFF\n`));
  assert.ok(orders.includes("\n6. Задачу или вопрос для другой команды Herdr не отправляй её участникам: передай своему lead'у «web»"));
  assert.ok(!orders.includes("Другие команды Herdr"));
});

test("a second team: its lead knows the first team, both leads may message each other, members may not", () => {
  const { home, run, teamFile, read, allow } = setup();
  run(teamFile("shop", shop));
  run(teamFile("ops", "boss ~/boss Ops coordinator\ndb ~/db Database\n"));

  const boss = read("ops", "boss.md");
  assert.ok(boss.includes(`\n«shop» — lead «web»:\n- «web»: ${home}/web — Next.js frontend: pages, components\n- «bff»: ${home}/bff — Node.js BFF\n`));
  assert.ok(!boss.includes("пока нет"));
  assert.deepStrictEqual(allow("ops", "boss.settings.json"), [...may("db", "web"), `Bash(${self} --teams)`]);
  assert.deepStrictEqual(allow("ops", "db.settings.json"), may("boss"));
  assert.strictEqual(JSON.parse(read("ops", "db.settings.json")).statusLine, undefined); // no graph installed here
  // the first team's lead got the new lead added, once, even when the second team starts again
  run(teamFile("ops", "boss ~/boss Ops coordinator\ndb ~/db Database\n"));
  assert.deepStrictEqual(allow("shop", "web.settings.json"), [...may("bff", "orders"), `Bash(${self} --teams)`, ...may("boss")]);
  assert.deepStrictEqual(allow("shop", "bff.settings.json"), may("web", "orders"));
  assert.strictEqual(
    run("--teams"),
    `«ops» — lead «boss»:\n- «boss»: ${home}/boss — Ops coordinator\n- «db»: ${home}/db — Database\n` +
      `«shop» — lead «web»:\n- «web»: ${home}/web — Next.js frontend: pages, components\n- «bff»: ${home}/bff — Node.js BFF\n- «orders»: ${home}/orders — Orders service\n`,
  );
});
