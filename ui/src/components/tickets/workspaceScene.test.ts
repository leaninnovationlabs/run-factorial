import { describe, expect, it } from "vitest";
import type { StepRun } from "../../api/types/tickets";
import { run } from "../../pages/TicketPage.fixture";
import { type ParkFacts, sceneOf, workspaceTotals } from "./workspaceScene";

let next = 1;
const agent = (extra: Partial<StepRun>) =>
  run(next++, "build", 1, "succeeded", {
    superseded_at: null,
    forced_by: null,
    ...extra,
  }) as StepRun;
const gate = (extra: Partial<StepRun>) =>
  run(next++, "gate", 1, "waiting", {
    kind: "human_gate",
    superseded_at: null,
    ...extra,
  }) as StepRun;

describe("workspaceTotals", () => {
  it("totals agent runs that are not superseded, forced ones included, and no gate", () => {
    const t = workspaceTotals([
      agent({ input_tokens: 100, cost_usd: "1.00" }),
      agent({ input_tokens: 50, cost_usd: "0.50", forced_by: "ada" }),
      agent({ input_tokens: 999, cost_usd: "9.00", superseded_at: "2026-12-01T00:00:00Z" }),
      gate({ input_tokens: null }),
    ]);
    expect(t.input).toBe(150);
    expect(t.cost).toBe("1.50");
  });
});

describe("sceneOf", () => {
  it("reads a session idle at its prompt as running until a park is recorded", () => {
    const idle = agent({ step_name: "build", status: "idle", generation: 1 });
    const ticket = { status: "running", current_step: "build", park_reason: null } as never;
    expect(sceneOf(ticket, [idle], new Map())).toBe("running");
    const park: ParkFacts = {
      reason: "parked",
      at: "2026-12-01T00:00:00Z",
      by: null,
      question: "Which?",
    };
    expect(sceneOf(ticket, [idle], new Map([[idle.id, park]]))).toBe("waiting");
  });
});
