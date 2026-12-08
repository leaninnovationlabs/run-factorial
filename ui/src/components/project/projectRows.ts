/**
 * A project as the Projects page draws it: the list's row, with the two reads that fill it in.
 *
 * Three reads arrive apart: the list (who the projects are), the board (where their tickets
 * are) and the sums (what they have delivered and spent). A card is drawn from the first alone,
 * so each of the other two says where it stands.
 */

import type { ProjectListItem, ProjectUsage } from "../../api/types/projects";
import { type IssueNode, laneOf } from "../factory-board";

/** A read a card does not wait for. `failed` draws what `loading` would have hidden as absent. */
export type ReadState = "loading" | "ready" | "failed";

export function readState(query: { data: unknown; error: unknown }): ReadState {
  if (query.data !== undefined) return "ready";
  return query.error ? "failed" : "loading";
}

export interface ProjectRow {
  project: ProjectListItem;
  usage: ProjectUsage | undefined;
  /** The project's tickets on the board: open ones, and those closed within the board's window. */
  nodes: IssueNode[];
  /** Every ticket outside Done, which is the dashboard's own open count. */
  open: number;
  /** Tickets in Gate and Error: the ones that move only when a person does. */
  waiting: number;
}

export function projectRow(
  project: ProjectListItem,
  usage: ProjectUsage | undefined,
  nodes: IssueNode[],
): ProjectRow {
  let open = 0;
  let waiting = 0;
  for (const node of nodes) {
    const lane = laneOf(node);
    if (lane !== "done") open += 1;
    if (lane === "gate" || lane === "error") waiting += 1;
  }
  return { project, usage, nodes, open, waiting };
}

export type ProjectSort = "open" | "velocity" | "spend" | "lastRun";

export const PROJECT_SORTS: { value: ProjectSort; label: string }[] = [
  { value: "open", label: "Open tickets" },
  { value: "velocity", label: "Velocity" },
  { value: "spend", label: "Spend" },
  { value: "lastRun", label: "Last run" },
];

export const isProjectSort = (value: string | undefined): value is ProjectSort =>
  PROJECT_SORTS.some((sort) => sort.value === value);

/** Which read a sort ranks by, so the page knows when the ranking can be trusted. */
export const SORT_READS: Record<ProjectSort, "board" | "usage"> = {
  open: "board",
  velocity: "usage",
  spend: "usage",
  lastRun: "usage",
};

/** Ascending. A project with no figure sorts as the least of it, never as a gap in the middle. */
export const COMPARE_PROJECTS: Record<ProjectSort, (a: ProjectRow, b: ProjectRow) => number> = {
  open: (a, b) => a.open - b.open,
  velocity: (a, b) => (a.usage?.velocity_per_week ?? -1) - (b.usage?.velocity_per_week ?? -1),
  spend: (a, b) => Number(a.usage?.cost_usd ?? 0) - Number(b.usage?.cost_usd ?? 0),
  lastRun: (a, b) => (a.usage?.last_run_at ?? "").localeCompare(b.usage?.last_run_at ?? ""),
};
