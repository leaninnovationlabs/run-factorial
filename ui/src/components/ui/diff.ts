/**
 * Unified-diff parsing for `DiffBlock`. The diffs come from `difflib.unified_diff`
 * (`mcp_server/chat/twins.py::_diff`): `--- a/<path>` or `--- /dev/null`, `+++ b/<path>`, `@@`
 * hunks, several files concatenated with no separator.
 *
 * Strict mode follows the hunk counts, because a removed line `-- x` reads `--- x` and a prefix
 * alone would call it a file header. Lenient mode is for a markdown fence that has no counts.
 */

export type DiffLineKind = "file" | "hunk" | "add" | "del" | "ctx" | "meta";

export interface DiffLine {
  kind: DiffLineKind;
  text: string;
}

const HUNK = /^@@ -\d+(?:,(\d+))? \+\d+(?:,(\d+))? @@/;

export function parseUnifiedDiff(
  text: string,
  options: { lenient?: boolean } = {},
): DiffLine[] | null {
  const raw = text.split("\n");
  if (raw[raw.length - 1] === "") raw.pop();
  if (raw.length === 0) return null;
  return options.lenient ? lenient(raw) : strict(raw);
}

function strict(raw: string[]): DiffLine[] | null {
  const lines: DiffLine[] = [];
  let oldLeft = 0;
  let newLeft = 0;
  let hunks = 0;
  for (const line of raw) {
    let kind: DiffLineKind;
    if (oldLeft > 0 || newLeft > 0) {
      if (line.startsWith("\\")) kind = "meta";
      else if (line.startsWith("-")) {
        kind = "del";
        oldLeft--;
      } else if (line.startsWith("+")) {
        kind = "add";
        newLeft--;
      } else {
        kind = "ctx";
        oldLeft--;
        newLeft--;
      }
    } else {
      const hunk = HUNK.exec(line);
      if (hunk) {
        kind = "hunk";
        oldLeft = Number(hunk[1] ?? 1);
        newLeft = Number(hunk[2] ?? 1);
        hunks++;
      } else if (line.startsWith("---") || line.startsWith("+++")) kind = "file";
      else kind = "meta";
    }
    lines.push({ kind, text: line });
  }
  return hunks > 0 ? lines : null;
}

function lenient(raw: string[]): DiffLine[] | null {
  const lines: DiffLine[] = [];
  let inHunk = false;
  let changed = false;
  raw.forEach((line, i) => {
    let kind: DiffLineKind;
    if (line.startsWith("@@")) {
      kind = "hunk";
      inHunk = true;
    } else if (isFileHeader(line, raw[i + 1], inHunk)) {
      kind = "file";
      inHunk = false;
    } else if (line.startsWith("+")) kind = "add";
    else if (line.startsWith("-")) kind = "del";
    else kind = "ctx";
    if (kind === "add" || kind === "del") changed = true;
    lines.push({ kind, text: line });
  });
  return changed ? lines : null;
}

/** Inside a hunk with no counts, only a `---` and `+++` pair or a `diff --git` starts a file. */
function isFileHeader(line: string, next: string | undefined, inHunk: boolean): boolean {
  if (line.startsWith("diff --git ")) return true;
  if (!inHunk) return line.startsWith("---") || line.startsWith("+++");
  return line.startsWith("---") && (next?.startsWith("+++") ?? false);
}

type Op = { kind: " " | "-" | "+"; line: string };

/** Marks a last line with no newline, so a change to the newline alone is a changed line. */
const NO_EOL = "\u0000";

function linesOf(text: string): string[] {
  if (text === "") return [];
  const lines = text.split("\n");
  if (lines[lines.length - 1] === "") lines.pop();
  else lines[lines.length - 1] += NO_EOL;
  return lines;
}

/** A line LCS: O(n·m), which config files of a few hundred lines afford. */
function lineOps(a: string[], b: string[]): Op[] {
  const n = a.length;
  const m = b.length;
  const width = m + 1;
  // lcs[i * width + j]: the longest common run of a[i..] and b[j..].
  const lcs = new Uint32Array((n + 1) * width);
  const at = (i: number, j: number) => lcs[i * width + j] ?? 0;
  for (let i = n - 1; i >= 0; i--)
    for (let j = m - 1; j >= 0; j--)
      lcs[i * width + j] =
        a[i] === b[j] ? at(i + 1, j + 1) + 1 : Math.max(at(i + 1, j), at(i, j + 1));
  const ops: Op[] = [];
  let i = 0;
  let j = 0;
  while (i < n || j < m) {
    if (i < n && j < m && a[i] === b[j]) {
      ops.push({ kind: " ", line: a[i] ?? "" });
      i++;
      j++;
    } else if (i < n && (j === m || at(i + 1, j) >= at(i, j + 1))) {
      ops.push({ kind: "-", line: a[i] ?? "" });
      i++;
    } else {
      ops.push({ kind: "+", line: b[j] ?? "" });
      j++;
    }
  }
  return ops;
}

/** `newText` against `oldText` as one file's unified diff, in the shape `parseUnifiedDiff` reads
 *  strictly; "" when nothing changed. */
export function unifiedDiff(oldText: string, newText: string, path: string, context = 3): string {
  const ops = lineOps(linesOf(oldText), linesOf(newText));
  const changes = ops.flatMap((op, index) => (op.kind === " " ? [] : [index]));
  if (changes.length === 0) return "";
  const out = [`--- a/${path}`, `+++ b/${path}`];
  let k = 0;
  while (k < changes.length) {
    const first = changes[k] ?? 0;
    const start = Math.max(0, first - context);
    let end = Math.min(ops.length, first + context + 1);
    while (k + 1 < changes.length && (changes[k + 1] ?? 0) - context <= end) {
      k++;
      end = Math.min(ops.length, (changes[k] ?? 0) + context + 1);
    }
    k++;
    const before = ops.slice(0, start);
    const hunk = ops.slice(start, end);
    const count = (ops: Op[], skip: Op["kind"]) => ops.filter((op) => op.kind !== skip).length;
    const oldCount = count(hunk, "+");
    const newCount = count(hunk, "-");
    // An empty side names the line before it, as `diff -u` does.
    const oldStart = count(before, "+") + (oldCount === 0 ? 0 : 1);
    const newStart = count(before, "-") + (newCount === 0 ? 0 : 1);
    out.push(`@@ -${oldStart},${oldCount} +${newStart},${newCount} @@`);
    for (const op of hunk) {
      if (!op.line.endsWith(NO_EOL)) out.push(op.kind + op.line);
      else out.push(op.kind + op.line.slice(0, -1), "\\ No newline at end of file");
    }
  }
  return `${out.join("\n")}\n`;
}
