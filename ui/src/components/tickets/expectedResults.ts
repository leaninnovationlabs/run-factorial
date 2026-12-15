import type { StepRun } from "../../api/types/tickets";

export type ExpectedMark = "holds" | "fails" | "unknown" | null;

/**
 * The selected attempt's expected results: its recorded checks when it has them, else every call
 * of the pinned step's postconditions with no mark. A run recorded before checks were kept, or a
 * gate, is listed unmarked rather than shown as failed.
 */
export function expectedResults(
  run: StepRun,
  pinnedCalls: string[],
): { call: string; mark: ExpectedMark }[] {
  // `==`: a server older than `checks` sends no key at all.
  if (run.checks == null) return pinnedCalls.map((call) => ({ call, mark: null }));
  return run.checks.map((check) => ({
    call: check.call,
    mark: check.holds === true ? "holds" : check.holds === false ? "fails" : "unknown",
  }));
}
