import { describe, expect, it } from "vitest";
import type { StepRun } from "../../api/types/tickets";
import { run } from "../../pages/TicketPage.fixture";
import type { ProcessConfigLike } from "../flow";
import { stepGroups, upNext } from "./stepGroups";
import type { ParkFacts } from "./workspaceScene";

const at = (minute: number) => `2026-12-01T00:${String(minute).padStart(2, "0")}:00Z`;
const make = (id: number, step: string, attempt: number, status: string, extra = {}) =>
  run(id, step, attempt, status, {
    superseded_at: null,
    forced_by: null,
    created_at: at(id),
    started_at: at(id),
    ...extra,
  }) as StepRun;

const config: ProcessConfigLike = {
  entry: { step: "build" },
  terminal: { step: "done" },
  steps: [
    { name: "build", kind: "agent", next: "review" },
    { name: "review", kind: "agent", next: "code_review_gate" },
    { name: "code_review_gate", kind: "human_gate", next: "done" },
  ],
};

describe("stepGroups", () => {
  it("lists every attempt latest first, set-aside ones included", () => {
    const runs = [
      make(1, "build", 1, "failed", { generation: 1 }),
      make(2, "build", 2, "succeeded", { superseded_at: at(3) }),
      make(4, "build", 3, "running", { generation: 2 }),
    ];
    const groups = stepGroups(runs, "running", new Map());
    expect(groups[0]?.attempts.map((a) => a.run.attempt)).toEqual([3, 2, 1]);
    expect(groups[0]?.attempts.map((a) => a.tone)).toEqual(["running", "set_aside", "set_aside"]);
  });

  it("orders groups by latest activity and badges only the latest current run", () => {
    const review = make(3, "review", 1, "idle", { started_at: at(10) });
    const runs = [
      make(1, "build", 1, "failed", { ended_at: at(2) }),
      make(2, "build", 2, "succeeded", { ended_at: at(3) }),
      review,
    ];
    const park: ParkFacts = { reason: "parked", at: at(5), by: null, question: "Which?" };
    const groups = stepGroups(runs, "waiting", new Map([[review.id, park]]));
    expect(groups.map((g) => [g.step, g.badge])).toEqual([
      ["review", "Needs input"],
      ["build", null],
    ]);
  });
});

describe("stepGroups at a gate whose pull request closed unmerged", () => {
  it("offers no Approve badge", () => {
    const runs = [
      make(1, "build", 1, "succeeded", { ended_at: at(2) }),
      make(2, "code_review_gate", 1, "waiting", { kind: "human_gate" }),
    ];
    const badge = (closed: boolean) =>
      stepGroups(runs, "gate", new Map(), undefined, closed).find(
        (g) => g.step === "code_review_gate",
      )?.badge;
    expect(badge(false)).toBe("Approve");
    expect(badge(true)).toBeNull();
  });
});

describe("stepGroups after a restart", () => {
  it("sets every earlier generation's attempt aside before the new one runs", () => {
    const runs = [make(1, "build", 1, "succeeded"), make(2, "review", 1, "running")];
    const tones = stepGroups(runs, "queued", new Map(), 2).flatMap((g) =>
      g.attempts.map((a) => a.tone),
    );
    expect(tones).toEqual(["set_aside", "set_aside"]);
  });
});

describe("upNext", () => {
  it("takes Up next from the pinned next edges", () => {
    const runs = [make(1, "build", 1, "succeeded"), make(2, "review", 1, "running")];
    expect(upNext(config, runs).map((s) => s.step)).toEqual(["code_review_gate", "done"]);
    const rework = [
      make(1, "build", 1, "succeeded"),
      make(2, "review", 1, "succeeded"),
      make(3, "code_review_gate", 1, "rejected", { kind: "human_gate" }),
      make(4, "build", 2, "running"),
    ];
    expect(upNext(config, rework).map((s) => s.step)).toEqual([
      "review",
      "code_review_gate",
      "done",
    ]);
  });
});
