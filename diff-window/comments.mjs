// Hunk extension of the diff window: the comments the user writes in Hunk (c, Ctrl+S) go to a file, diff-window.py sends
// them to the agent. It also says there if a comment is being written: Esc is for Hunk then and does not close the window.
import { renameSync, writeFileSync } from "node:fs";

export default function (hunk) {
  const file = process.env.HERDR_TEAM_COMMENTS;
  if (!file) return;
  const comments = new Map();
  let opened = 0, writing = 0, draft; // writing: a new number for each opened box, the window knows which one Esc has closed
  const save = () => {
    writeFileSync(`${file}.new`, JSON.stringify({ writing, comments: [...comments.values()] }));
    renameSync(`${file}.new`, file); // never half a file
  };
  const open = (id) => {
    [writing, draft] = [++opened, id];
    save();
  };
  const note = ({ note }) => {
    if (note.draft) return note.id !== draft && open(note.id); // opened with the mouse: no command tells about it
    [writing, draft] = [0];
    const { filePath, side, line, oldRange, newRange, body } = note;
    comments.set(note.id, { path: filePath, side, line, range: (side === "old" ? oldRange : newRange) ?? [line, line], text: body });
    save();
  };
  hunk.on("note_created", note);
  hunk.on("note_edited", note);
  hunk.on("note_changed", ({ kind, note }) => kind === "removed" && comments.delete(note.id) && save());
  try {
    // the box of a comment is open before anything is typed in it
    hunk.on("command_executed", ({ commandId }) => {
      if (/^hunk\.review\.(startNote|editActiveNote|replyToActiveNote)$/.test(commandId)) open();
    });
  } catch {} // an older Hunk does not know this event: then only the first letter tells
}
