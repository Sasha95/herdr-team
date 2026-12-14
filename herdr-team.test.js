const test = require("node:test");
const assert = require("node:assert");
const { execFileSync } = require("node:child_process");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

test("starts missing teammates with team rules, leaves running ones alone", () => {
  const home = fs.mkdtempSync(path.join(os.tmpdir(), "herdr-team-"));
  // fake herdr: "bff" already runs; the first agent start finds the new shell busy
  const fake = path.join(home, "herdr");
  fs.writeFileSync(
    fake,
    `#!/bin/sh
printf '%s\\n' "$*" >> '${home}/calls'
case "$1 $2" in
  "api snapshot") echo '{"result":{"snapshot":{"agents":[{"name":"bff","pane_id":"w9:p1"}]}}}' ;;
  "workspace create") echo '{"result":{"root_pane":{"pane_id":"w1:p1"}}}' ;;
  "agent start")
    if [ -f '${home}/busy' ]; then echo '{"result":{"type":"agent_started"}}'
    else touch '${home}/busy'; echo '{"error":{"code":"agent_pane_busy"}}'; fi ;;
esac
`,
    { mode: 0o755 },
  );
  const team = path.join(home, "shop.txt");
  fs.writeFileSync(
    team,
    "# name path role\nweb  ~/web   Next.js frontend: pages,  components\n\nbff  ~/bff   Node.js BFF\norders ~/orders Orders service\n",
  );

  const out = execFileSync("sh", [path.join(__dirname, "herdr-team"), team], {
    env: { ...process.env, HOME: home, XDG_STATE_HOME: path.join(home, "state"), HERDR_BIN_PATH: fake },
    encoding: "utf8",
  });

  const rules = path.join(home, "state", "herdr-team", "shop");
  const start = (name) =>
    `agent start ${name} --kind claude --pane w1:p1 -- --append-system-prompt-file ${rules}/${name}.md --settings ${rules}/${name}.settings.json`;
  assert.strictEqual(out, `web: agent_started (w1:p1, ${home}/web)\nbff: уже запущен\norders: agent_started (w1:p1, ${home}/orders)\n`);
  assert.deepStrictEqual(fs.readFileSync(path.join(home, "calls"), "utf8").trim().split("\n"), [
    "api snapshot",
    `workspace create --cwd ${home}/web --no-focus`,
    start("web"),
    start("web"),
    "api snapshot",
    "api snapshot",
    `workspace create --cwd ${home}/orders --no-focus`,
    start("orders"),
  ]);
  // every teammate may message and wait for each of the others, and only them
  assert.deepStrictEqual(JSON.parse(fs.readFileSync(path.join(rules, "web.settings.json"), "utf8")), {
    permissions: {
      allow: [
        "Bash(herdr agent prompt bff:*)",
        "Bash(herdr agent wait bff:*)",
        "Bash(herdr agent prompt orders:*)",
        "Bash(herdr agent wait orders:*)",
      ],
    },
  });
  const web = fs.readFileSync(path.join(rules, "web.md"), "utf8");
  assert.ok(web.startsWith(`Ты — агент «web» в команде агентов Herdr. Твой проект: ${home}/web — Next.js frontend: pages, components.\n`));
  assert.ok(web.includes(`\n- «bff»: ${home}/bff — Node.js BFF\n- «orders»: ${home}/orders — Orders service\n\nПравила команды:`));
  assert.ok(!web.includes("- «web»"));
  assert.ok(web.includes('herdr agent prompt <имя> "[от web] <текст>"'));
  const orders = fs.readFileSync(path.join(rules, "orders.md"), "utf8");
  assert.ok(orders.includes(`- «web»: ${home}/web — Next.js frontend: pages, components\n- «bff»: ${home}/bff — Node.js BFF\n`));
});
