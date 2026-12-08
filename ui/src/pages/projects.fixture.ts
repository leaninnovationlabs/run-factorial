/** One organization's projects as the Projects page reads them: the list, the board and the sums. */

import type { ProjectListItem, ProjectsUsage, ProjectUsage } from "../api/types/projects";
import type { OverviewResponse, OverviewTicket } from "../api/types/tickets";

const WEEKS = [
  "2026-07-27",
  "2026-08-03",
  "2026-08-10",
  "2026-08-17",
  "2026-08-24",
  "2026-08-31",
  "2026-09-07",
  "2026-09-14",
];

export function listed(id: number, over: Partial<ProjectListItem> = {}): ProjectListItem {
  return {
    id,
    name: `project ${id}`,
    github_repo: `acme/repo-${id}`,
    description: null,
    settings: {},
    active: true,
    created_at: "2026-09-01T09:00:00Z",
    ...over,
  };
}

export function usageOf(id: number, over: Partial<ProjectUsage> = {}): ProjectUsage {
  return {
    project_id: id,
    done: 0,
    velocity_per_week: null,
    done_by_week: WEEKS.map((week_start) => ({ week_start, done: 0 })),
    cost_usd: "0",
    cost_estimated: false,
    last_run_at: null,
    ...over,
  };
}

export const usage = (...projects: ProjectUsage[]): ProjectsUsage => ({
  as_of: "2026-09-14T12:00:00Z",
  projects,
});

type LaneCounts = Partial<
  Record<"admitted" | "running" | "gate" | "error" | "retrying" | "done", number>
>;

const SHAPE: Record<keyof Required<LaneCounts>, Partial<OverviewTicket>> = {
  admitted: { status: "running", runs: 0, attempt: null, latest_run_status: null },
  running: { status: "running", runs: 2, attempt: 1, latest_run_status: "running" },
  retrying: { status: "running", runs: 4, attempt: 2, latest_run_status: "running" },
  gate: { status: "waiting_gate", runs: 3, attempt: 1, latest_run_status: "waiting" },
  error: { status: "blocked", runs: 5, attempt: 3, latest_run_status: "failed" },
  done: { status: "done", runs: 6, attempt: null, latest_run_status: "approved" },
};

/** The board's answer for these projects, with `lanes[id]` tickets in each lane. */
export function overview(
  projects: ProjectListItem[],
  lanes: Record<number, LaneCounts> = {},
): OverviewResponse {
  const tickets: OverviewTicket[] = [];
  let id = 1000;
  for (const [project, counts] of Object.entries(lanes)) {
    for (const [lane, count] of Object.entries(counts) as [keyof typeof SHAPE, number][]) {
      for (let n = 0; n < count; n += 1) {
        id += 1;
        tickets.push({
          ticket_id: id,
          project_id: Number(project),
          external_key: String(id),
          title: null,
          current_step: "build",
          status: "running",
          process_key: "simple",
          latest_run_status: null,
          park_reason: null,
          runs: 0,
          attempt: null,
          cost_usd: "0",
          cost_estimated: false,
          tokens: 0,
          minutes: 0,
          quarantined_at: null,
          ...SHAPE[lane],
        });
      }
    }
  }
  return {
    projects: projects.map((each) => ({ id: each.id, name: each.name, active: each.active })),
    tickets,
    done_days: 7,
  };
}
