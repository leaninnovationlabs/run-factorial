import { describe, expect, it } from "vitest";
import type { RunInput, StepRun } from "../../api/types/tickets";
import { run } from "../../pages/TicketPage.fixture";
import type { ProcessConfigLike } from "../flow";
import { closeTab, defaultTabs, fromLegacy, inputDocs } from "./workspaceTabs";

const make = (id: number, step: string, attempt: number, status: string, extra = {}) =>
  run(id, step, attempt, status, { superseded_at: null, forced_by: null, ...extra }) as StepRun;

const config: ProcessConfigLike = {
  entry: { step: "plan" },
  terminal: { step: "done" },
  steps: [
    { name: "plan", kind: "agent", next: "build" },
    { name: "build", kind: "agent", next: "review" },
    { name: "review", kind: "agent", next: "code_review_gate" },
    {
      name: "code_review_gate",
      kind: "human_gate",
      next: "done",
      gate: { onReject: { rerunStep: "build" } },
    },
  ],
};

const runs = [
  make(9, "plan", 1, "succeeded"),
  make(10, "build", 1, "succeeded"),
  make(11, "review", 1, "failed"),
  make(12, "review", 2, "idle"),
];

describe("workspace tabs", () => {
  it("opens the current and previous agent step for a waiting ticket, the current selected", () => {
    expect(defaultTabs("waiting", runs, config)).toEqual({
      open: ["step:review", "step:build"],
      selected: "step:review",
      runFor: {},
      view: "transcript",
    });
  });

  it("opens the gate and the step it reviews at a gate", () => {
    const atGate = [
      ...runs.slice(0, 3),
      make(12, "review", 2, "succeeded"),
      make(13, "code_review_gate", 1, "waiting", { kind: "human_gate" }),
    ];
    const tabs = defaultTabs("gate", atGate, config);
    expect(tabs.open).toEqual(["step:code_review_gate", "step:build"]);
    expect(tabs.selected).toBe("step:code_review_gate");
  });

  it("maps an old terminal link to that attempt's step tab in Terminal", () => {
    const t = fromLegacy(new URLSearchParams("terminal=11"), runs);
    expect(t).toEqual({
      open: ["step:review"],
      selected: "step:review",
      runFor: { review: 11 },
      view: "terminal",
    });
  });

  it("selects the first remaining step tab when the selected one closes", () => {
    const tabs = defaultTabs("waiting", runs, config);
    const one = closeTab(tabs, "step:review", runs);
    expect(one.selected).toBe("step:build");
    expect(closeTab(one, "step:build", runs)).toMatchObject({ open: [], selected: null });
  });
});

const answer = (text: string): RunInput => ({
  name: "Your answer",
  kind: "answer",
  path: null,
  url: null,
  text,
  at: null,
});

describe("inputDocs", () => {
  it("gives each answer its own tab so a later answer does not open the first", () => {
    expect(inputDocs([answer("one"), answer("two")]).map((doc) => doc.path)).toEqual([
      "Your answer",
      "Your answer 2",
    ]);
  });
});
