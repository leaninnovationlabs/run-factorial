import { describe, expect, it } from "vitest";
import type { OverviewTicket, TicketListItem } from "../../api/types/tickets";
import { laneOf, toBoard } from "../factory-board";
import { laneOfTicket } from "./lane";

function ticket(over: Partial<TicketListItem> = {}): TicketListItem {
  return {
    id: 1,
    external_key: "1",
    title: null,
    current_step: "build",
    status: "running",
    latest_run_status: "running",
    park_reason: null,
    owner_at_admission: "",
    process_version_id: 1,
    process_key: "simple",
    attempts: 2,
    attempt: 1,
    input_tokens: 0,
    output_tokens: 0,
    cost_usd: "0",
    cost_estimated: false,
    admitted_at: "2026-09-01T09:00:00Z",
    closed_at: null,
    quarantined_at: null,
    updated_at: "2026-09-14T11:00:00Z",
    ...over,
  };
}

describe("laneOfTicket", () => {
  it("files a running ticket that has not run under Admitted, and a second attempt under Retrying", () => {
    expect(laneOfTicket(ticket({ attempts: 0, attempt: null, latest_run_status: null }))).toBe(
      "admitted",
    );
    expect(laneOfTicket(ticket())).toBe("running");
    expect(laneOfTicket(ticket({ attempt: 2 }))).toBe("retrying");
  });

  it("files a running ticket stopped after errors under Error, not under Admitted or Retrying", () => {
    const stopped = { quarantined_at: "2026-09-14T10:00:00Z" };
    expect(laneOfTicket(ticket({ ...stopped, attempts: 0, attempt: null }))).toBe("error");
    expect(laneOfTicket(ticket({ ...stopped, attempt: 2 }))).toBe("error");
  });

  it("agrees with the board about the same ticket", () => {
    const cases: Partial<TicketListItem>[] = [
      { attempts: 0, attempt: null, latest_run_status: null },
      {},
      { attempt: 3 },
      { status: "waiting_gate" },
      { status: "blocked", latest_run_status: "interrupted", park_reason: "user" },
      { status: "blocked", latest_run_status: "rejected" },
      { status: "done", closed_at: "2026-09-13T12:00:00Z" },
    ];
    for (const over of cases) {
      const row = ticket(over);
      const onBoard: OverviewTicket = {
        ticket_id: row.id,
        project_id: 1,
        external_key: row.external_key,
        title: row.title,
        current_step: row.current_step,
        status: row.status,
        process_key: row.process_key,
        latest_run_status: row.latest_run_status,
        park_reason: row.park_reason,
        runs: row.attempts,
        attempt: row.attempt ?? null,
        cost_usd: "0",
        cost_estimated: false,
        tokens: 0,
        minutes: 0,
        quarantined_at: row.quarantined_at,
      };
      const [node] = toBoard({
        projects: [{ id: 1, name: "p", active: true }],
        tickets: [onBoard],
        done_days: 7,
      }).nodes;
      expect(node).toBeDefined();
      if (node) expect(laneOfTicket(row)).toBe(laneOf(node));
    }
  });
});
