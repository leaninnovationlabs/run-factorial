/**
 * The problems panel's entries: every problem the checks found in the draft's files, one row
 * each, sorted by file and then by line so they read in the order the files do.
 *
 * Two checks feed it. The live check judges the process text as it is typed: the parser's errors
 * (`issues`, or the bare `errors` from a server that sends no issues) and the lint layer's
 * warnings. Validate judges the whole draft and names a problem's file. A problem both found is
 * listed once.
 */

import type { DraftCheck } from "../../api/types/config";
import type { LintWarning, ProcessValidateResult } from "../../api/types/requests";

export type ProblemTone = "error" | "warning";

export interface Problem {
  /** The same problem keeps its key from one check to the next, though its line may move, so
   *  a selection outlives a recheck. */
  key: string;
  tone: ProblemTone;
  /** The config file it is in; null is the process file. */
  path: string | null;
  /** 1-based and inclusive; null when the server found no lines. */
  line: number | null;
  endLine: number | null;
  message: string;
  /** A warning's lint code. */
  code?: string;
  /** The path into the YAML the problem names, shown when it has no line. */
  where?: string | null;
  hint?: string | null;
}

export function editorProblems({
  verdict,
  check,
  processPath,
}: {
  verdict?: ProcessValidateResult;
  check?: DraftCheck;
  /** The process file's own path, which Validate can name it by: it is the same file. */
  processPath?: string;
}): Problem[] {
  const found = new Map<string, Problem>();
  const add = (problem: Problem) => {
    if (!found.has(problem.key)) found.set(problem.key, problem);
  };
  if (verdict && !verdict.valid) {
    const issues = verdict.issues?.length
      ? verdict.issues
      : verdict.errors.map((message) => ({ message, where: null, line: null, end_line: null }));
    for (const issue of issues)
      add(error(null, issue.message, issue.where, issue.line, issue.end_line));
  }
  for (const warning of verdict?.warnings ?? []) add(fromWarning(warning));
  if (check && !check.valid) {
    for (const problem of check.problems)
      add({
        ...error(
          problem.path === processPath ? null : problem.path,
          problem.message,
          problem.where ?? null,
          problem.line ?? null,
          problem.end_line ?? null,
        ),
        hint: problem.hint,
      });
  }
  return [...found.values()].sort(byPlace);
}

function error(
  path: string | null,
  message: string,
  where: string | null,
  line: number | null,
  endLine: number | null,
): Problem {
  return {
    key: `error|${path ?? ""}|${where ?? ""}|${message}`,
    tone: "error",
    path,
    line,
    endLine: endLine ?? line,
    message,
    where,
  };
}

function fromWarning(warning: LintWarning): Problem {
  const line = warning.line ?? null;
  return {
    key: `warning||${warning.code}|${warning.loc}|${warning.msg}`,
    tone: "warning",
    path: null,
    line,
    endLine: warning.end_line ?? line,
    message: warning.msg,
    code: warning.code,
    where: warning.loc,
  };
}

/** The process file first, then the others by path; within a file by line, a problem with no
 *  line last; an error before a warning on the same line. */
function byPlace(a: Problem, b: Problem): number {
  if (a.path !== b.path) {
    if (a.path === null) return -1;
    if (b.path === null) return 1;
    return a.path.localeCompare(b.path);
  }
  const lineA = a.line ?? Number.POSITIVE_INFINITY;
  const lineB = b.line ?? Number.POSITIVE_INFINITY;
  if (lineA !== lineB) return lineA - lineB;
  return a.tone === b.tone ? 0 : a.tone === "error" ? -1 : 1;
}

/** The problems of each file, by the path the explorer names it by: a problem in the process file
 *  (`path` null) under the process file's own path. */
export function problemsByFile(problems: Problem[], processPath: string): Map<string, Problem[]> {
  const byFile = new Map<string, Problem[]>();
  for (const problem of problems) {
    const path = problem.path ?? processPath;
    byFile.set(path, [...(byFile.get(path) ?? []), problem]);
  }
  return byFile;
}

/** The problems of one kind, or all of them with no kind given. */
export function ofTone(problems: Problem[], tone: ProblemTone | null): Problem[] {
  return tone === null ? problems : problems.filter((problem) => problem.tone === tone);
}
