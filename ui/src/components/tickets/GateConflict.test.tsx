// @vitest-environment happy-dom
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { describe, expect, it } from "vitest";
import type { StepRun } from "../../api/types/tickets";
import { run } from "../../pages/TicketPage.fixture";
import { mount } from "../../testDom";
import { GateConflict } from "./GateConflict";

const GITLAB = { kind: "gitlab", origin: "https://gitlab.example" };

async function shown(extra: Partial<StepRun>) {
  const gate = run(3, "spec_gate", 1, "waiting", {
    kind: "human_gate",
    mergeability: "conflicting",
    base_ref: "main",
    ...extra,
  }) as StepRun;
  const view = await mount(
    <QueryClientProvider client={new QueryClient()}>
      <GateConflict ticketId={1} run={gate} forge={GITLAB} />
    </QueryClientProvider>,
  );
  const text = view.container.textContent ?? "";
  await view.unmount();
  return text;
}

describe("GateConflict on GitLab", () => {
  it("says merge request where the lane has no step that can fix the conflict", async () => {
    expect(await shown({ can_fix_conflict: false })).toContain(
      "Merge the target branch into the merge request by hand.",
    );
  });

  it("says merge request while it waits for the next check", async () => {
    expect(await shown({ can_fix_conflict: true, conflict_fix_pending: true })).toContain(
      "Waiting for the next check of the merge request.",
    );
  });
});
