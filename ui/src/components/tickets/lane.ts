/**
 * The factory board's lanes, as the Tickets page's status filter.
 *
 * A lane on a project's card opens the project's Tickets page with its filter set to the lane
 * (`LANE_FILTER`). Running, Gate, Error and Done open the status that holds most of the lane.
 * Admitted and Retrying name no status: both are `running` tickets that the board tells apart by
 * their runs. So the filter offers each of them as an option, narrowed from the running tickets
 * by the board's rule (`laneOf`).
 */

import type { TicketListItem } from "../../api/types/tickets";
import { type Lane, laneOf } from "../factory-board";
import type { TicketFilter } from "./admissionFilter";

/** The two lanes the filter offers beside the statuses. */
export type RunningLane = Extract<Lane, "admitted" | "retrying">;

export function isRunningLane(value: string | undefined): value is RunningLane {
  return value === "admitted" || value === "retrying";
}

/** What a lane on a project's card opens. A status fits its lane closely, not exactly: Gate also
 *  draws interrupted tickets and ones waiting on an answer, which are `blocked`, and the board's
 *  Done holds exited tickets too, for its last seven days only. */
export const LANE_FILTER: Record<Lane, TicketFilter> = {
  admitted: "admitted",
  running: "running",
  gate: "waiting_gate",
  error: "blocked",
  retrying: "retrying",
  done: "done",
};

/** The lane the board files this row of a project's ticket list in. */
export function laneOfTicket(ticket: TicketListItem): Lane {
  return laneOf({
    status: ticket.status,
    latestRunStatus: ticket.latest_run_status,
    parkReason: ticket.park_reason,
    runs: ticket.attempts,
    attempt: ticket.attempt ?? null,
    quarantined: ticket.quarantined_at !== null,
  });
}
