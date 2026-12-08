import { describe, expect, it } from "vitest";
import type { StepRun } from "../../api/types/tickets";
import { run } from "../../pages/TicketPage.fixture";
import { forceOffer } from "./force";

describe("forceOffer", () => {
  it("offers Force complete on a waiting gate", () => {
    const gate = run(7, "spec_gate", 1, "waiting", {
      kind: "human_gate",
      forced_by: null,
      superseded_at: null,
    }) as StepRun;
    const offer = forceOffer(
      { id: 1, status: "waiting_gate", current_step: "spec_gate" },
      null,
      gate,
    );
    expect(offer?.withheld).toBeNull();
  });
});
