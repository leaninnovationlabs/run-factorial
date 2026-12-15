/** The transcript's pure helpers, tested alone. */

import { describe, expect, it } from "vitest";
import type { ActivityTurn } from "../../api/types/requests";
import { chatCalls, foldTurns } from "./Transcript";

describe("foldTurns", () => {
  const turn = (index: number, over: Partial<ActivityTurn> = {}): ActivityTurn => ({
    index,
    text: [],
    thinking: [],
    tools: [
      {
        tool: "Bash",
        target: `step ${index}`,
        ok: true,
        result: null,
        question: null,
        answer: null,
      },
    ],
    ...over,
  });
  const indexes = (turns: ActivityTurn[]) => foldTurns(turns).map((run) => run.map((t) => t.index));

  it("folds one-call turns into one run", () => {
    expect(indexes([turn(1, { text: ["Starting."] }), turn(2), turn(3)])).toEqual([[1, 2, 3]]);
  });

  it("breaks the run at text, reasoning and a question", () => {
    const asked = turn(4, {
      tools: [
        {
          tool: "AskUserQuestion",
          target: null,
          ok: true,
          result: null,
          question: "Q?",
          answer: null,
        },
      ],
    });
    expect(
      indexes([
        turn(1),
        turn(2, { text: ["Now tests."] }),
        turn(3, { thinking: ["hm"] }),
        asked,
        turn(5),
      ]),
    ).toEqual([[1], [2, 3], [4], [5]]);
  });

  it("keeps a live run's last turn out of the fold, as it can still gain text", () => {
    expect(indexes([turn(1), turn(2)])).toEqual([[1, 2]]);
    expect(foldTurns([turn(1), turn(2)], true).map((run) => run.map((t) => t.index))).toEqual([
      [1],
      [2],
    ]);
  });

  it("folds tool turns across a turn that only reasons, and keeps its reasoning", () => {
    const runs = foldTurns([turn(1), turn(2, { tools: [], thinking: ["why"] }), turn(3)]);
    expect(runs.map((run) => run.map((t) => t.index))).toEqual([[1, 2, 3]]);
    expect(runs[0]?.flatMap((t) => t.thinking)).toEqual(["why"]);
  });

  it("draws a call with no result as stopped once its run is not live", () => {
    const open = turn(1, {
      tools: [{ tool: "Bash", target: "x", ok: null, result: null, question: null, answer: null }],
    });
    const status = (live: boolean) => chatCalls([open], live)[0]?.payload.status;
    expect([status(true), status(false)]).toEqual(["running", "stopped"]);
  });
});
