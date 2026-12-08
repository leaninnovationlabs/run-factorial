/** The problems panel's rows: one per problem, each once, in file and line order. */

import { describe, expect, it } from "vitest";
import type { DraftCheck } from "../../api/types/config";
import type { ProcessValidateResult } from "../../api/types/requests";
import { editorProblems, problemsByFile } from "./problems";

const PROCESS = ".factorial/processes/process-standard.yaml";
const AGENT = ".factorial/agents/plan-agent/agent.yaml";

const invalid = (issues: ProcessValidateResult["issues"]): ProcessValidateResult => ({
  valid: false,
  errors: ["The process config is invalid:\n…"],
  issues,
  warnings: [],
});

const check = (problems: DraftCheck["problems"]): DraftCheck => ({
  valid: false,
  problems,
  warnings: [],
  would_write: [],
  would_delete: [],
});

describe("editorProblems", () => {
  it("lists the process file's problems by line, an error before a warning on one line", () => {
    const verdict: ProcessValidateResult = {
      valid: true,
      errors: [],
      warnings: [
        {
          code: "unknown-role",
          loc: "steps[plan].onSuccess.assign",
          msg: "W9",
          line: 9,
          end_line: 9,
        },
        { code: "missing-retry", loc: "defaults", msg: "W2", line: 2, end_line: 2 },
      ],
    };
    const problems = editorProblems({
      verdict,
      check: check([
        { path: null, message: "E9", hint: null, where: "steps.0.next", line: 9, end_line: 9 },
      ]),
    });
    expect(problems.map((p) => p.message)).toEqual(["W2", "E9", "W9"]);
  });

  it("puts the process file first, then the others by path, and a problem with no line last", () => {
    const problems = editorProblems({
      verdict: invalid([
        { message: "no line", where: null, line: null, end_line: null },
        { message: "line 4", where: "steps.0", line: 4, end_line: 6 },
      ]),
      check: check([{ path: AGENT, message: "agent", hint: "Fill it in.", line: 1, end_line: 1 }]),
    });
    expect(problems.map((p) => [p.path, p.message])).toEqual([
      [null, "line 4"],
      [null, "no line"],
      [AGENT, "agent"],
    ]);
    expect(problems[0]).toMatchObject({ line: 4, endLine: 6, tone: "error" });
    expect(problems[2]?.hint).toBe("Fill it in.");
  });

  it("lists a problem both checks found once, though Validate names the process file by path", () => {
    const issue = {
      message: "Step 'plan': next 'x' is not a step.",
      where: "steps.0.next",
      line: 3,
      end_line: 3,
    };
    const problems = editorProblems({
      verdict: invalid([issue]),
      check: check([{ path: PROCESS, hint: null, ...issue }]),
      processPath: PROCESS,
    });
    expect(problems).toHaveLength(1);
    expect(problems[0]?.path).toBeNull();
  });

  it("keeps a problem's key when a recheck finds it on another line", () => {
    const at = (line: number) =>
      editorProblems({
        verdict: invalid([
          { message: "Field required.", where: "steps.0.workspace", line, end_line: line },
        ]),
      })[0]?.key;
    expect(at(4)).toBe(at(7));
  });

  it("reads a server that sends no issues by its errors, with no lines", () => {
    const problems = editorProblems({
      verdict: {
        valid: false,
        errors: ["The file is empty or holds only comments."],
        warnings: [],
      },
    });
    expect(problems).toEqual([
      expect.objectContaining({ message: "The file is empty or holds only comments.", line: null }),
    ]);
  });
});

describe("problemsByFile", () => {
  it("files a process file problem under the process file's own path", () => {
    const problems = editorProblems({
      verdict: invalid([{ message: "process", where: null, line: 1, end_line: 1 }]),
      check: check([{ path: AGENT, message: "agent", hint: null, line: 2, end_line: 2 }]),
    });
    const byFile = problemsByFile(problems, PROCESS);
    expect([...byFile.keys()]).toEqual([PROCESS, AGENT]);
    expect(byFile.get(PROCESS)?.map((p) => p.message)).toEqual(["process"]);
  });
});
