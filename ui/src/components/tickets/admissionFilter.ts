import type { TicketStatus } from "../../api/types/tickets";
import { isRunningLane, type RunningLane } from "./lane";

/**
 * The one filter value on the project's Tickets table whose rows are not tickets.
 *
 * It selects the open issues that are NOT tickets yet — what the admission pass declined on its
 * last read — so it can never reach `GET /api/projects/{id}/tickets`, which takes statuses only.
 * Kept in its own module so both the control and the page can name it without the table and the
 * page importing each other.
 */
export const ADMISSION = "admission";

/** A status, one of the board's two lanes inside `running` (`lane.ts`), or Admission. */
export type TicketFilter = TicketStatus | RunningLane | typeof ADMISSION;

/** The status the tickets query should ask for, which is nothing at all while the admission
 *  filter is up: its rows come from the pending route instead. Admitted and Retrying ask for
 *  the running tickets, and the page narrows them. */
export function ticketStatus(value: TicketFilter | undefined): TicketStatus | undefined {
  if (value === undefined || value === ADMISSION) return undefined;
  return isRunningLane(value) ? "running" : value;
}
