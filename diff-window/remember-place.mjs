// Hunk extension of the diff window: the window opens again at the file and hunk where it was closed,
// for each folder and view. diff-window.py passes it to Hunk.
import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { homedir } from "node:os";
import { dirname, join } from "node:path";

const PLACES = join(process.env.XDG_STATE_HOME || join(homedir(), ".local/state"), "herdr-diff-window/places.json");

function places() {
  try {
    return JSON.parse(readFileSync(PLACES, "utf8"));
  } catch {
    return {}; // the first run, or a broken file: start from the top
  }
}

export default function (hunk) {
  const key = `${process.cwd()} ${process.argv[process.argv.indexOf("diff") + 1]}`; // hunk diff <what to compare with> …
  const last = places()[key]; // read now: the first hunk_viewed is the top of the diff
  let restored = !last;

  hunk.on("changeset_loaded", ({ changeset }, ctx) => {
    if (restored) return;
    restored = true;
    const file = changeset.files.find((f) => f.path === last.path);
    if (file) ctx.navigation.selectHunk(file.id, last.hunk); // Hunk clamps the index
  });

  // saved at each step: the window ends Hunk with SIGTERM, too fast for a shutdown handler
  hunk.on("hunk_viewed", ({ file, hunkIndex }) => {
    if (!restored) return;
    mkdirSync(dirname(PLACES), { recursive: true });
    writeFileSync(PLACES, JSON.stringify({ ...places(), [key]: { path: file.path, hunk: hunkIndex ?? 0 } }));
  });
}
