import { describe, expect, it } from "vitest";
import type { StepRun } from "../../api/types/tickets";
import { run } from "../../pages/TicketPage.fixture";
import { slimStatus } from "./slimStatus";
import type { ParkFacts } from "./workspaceScene";

const NOW = Date.parse("2026-12-01T12:00:00Z");
const earlier = (seconds: number) => new Date(NOW - seconds * 1000).toISOString();
const make = (attempt: number, status: string, extra: Partial<StepRun> = {}) =>
  run(attempt, "review", attempt, status, {
    superseded_at: null,
    forced_by: null,
    ...extra,
  }) as StepRun;

describe("slimStatus", () => {
  it("says how long a running attempt has run", () => {
    const running = make(2, "running", { started_at: earlier(252) });
    expect(slimStatus(running, "running", NOW, null)).toBe("Attempt 2 running · 4m 12s");
  });

  it("says an attempt waits for an answer, and since when", () => {
    const park: ParkFacts = { reason: "parked", at: earlier(180), by: null, question: "Which?" };
    const waiting = make(2, "interrupted", { started_at: earlier(600) });
    expect(slimStatus(waiting, "waiting", NOW, park)).toBe(
      "Attempt 2 waiting for your answer · asked 3m ago",
    );
  });

  it("says a gate waits for an Approve", () => {
    const gate = make(1, "waiting", { kind: "human_gate", started_at: earlier(60) });
    expect(slimStatus(gate, "gate", NOW, null)).toBe("Waiting for an Approve · 1m ago");
  });

  it("says a gate's pull request was closed without merging, not that it waits", () => {
    const gate = make(1, "waiting", { kind: "human_gate", started_at: earlier(60) });
    expect(slimStatus(gate, "gate", NOW, null, null, "PR #262")).toBe(
      "PR #262 was closed without merging · 1m ago",
    );
  });

  it("says why the attempt a ticket is blocked on failed", () => {
    const failed = make(1, "failed", {
      ended_at: earlier(18 * 60),
      checks: [{ call: 'checklist_done("plan.md")', holds: false }],
    });
    expect(slimStatus(failed, "blocked", NOW, null)).toBe(
      "Attempt 1 blocked · expected results missing · 18m ago",
    );
    expect(slimStatus(failed, null, NOW, null)).toBe(
      "Attempt 1 failed · expected results missing · 18m ago",
    );
  });

  it("says a session paused at its time limit", () => {
    const park: ParkFacts = { reason: "paused", at: earlier(300), by: null, question: null };
    const paused = make(1, "interrupted", { started_at: earlier(4000) });
    expect(slimStatus(paused, "paused", NOW, park)).toBe(
      "Attempt 1 paused at the session time limit · 5m ago",
    );
  });
});
