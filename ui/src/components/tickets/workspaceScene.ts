import type { StepRun, TicketDetail, TimelineEntry } from "../../api/types/tickets";
import { latestRunAt, type Role } from "../../status";

/** Where the ticket stands, as the workspace draws it: the design's W, R and G, then the other
 *  states of spec §5.11. */
export type Scene =
  | "waiting"
  | "running"
  | "gate"
  | "blocked"
  | "interrupted"
  | "parked"
  | "paused"
  | "failed"
  | "exited"
  | "done"
  | "queued";

export const SCENE_LOZENGE: Record<Scene, { label: string; role: Role }> = {
  waiting: { label: "Waiting", role: "warning" },
  running: { label: "Running", role: "information" },
  gate: { label: "At gate", role: "discovery" },
  blocked: { label: "Blocked", role: "danger" },
  interrupted: { label: "Interrupted", role: "warning" },
  parked: { label: "Waiting", role: "warning" },
  paused: { label: "Paused", role: "warning" },
  failed: { label: "Failed", role: "danger" },
  exited: { label: "Exited", role: "neutral" },
  done: { label: "Done", role: "success" },
  queued: { label: "Queued", role: "neutral" },
};

/** A run's park in force: `parked` an idle park, `paused` the wall-clock ceiling's,
 *  `interrupted` a person's stop. */
export interface ParkFacts {
  reason: "parked" | "paused" | "interrupted";
  at: string;
  by: string | null;
  /** What the session asked before it parked, from the idle spell the park ended. */
  question: string | null;
}

const text = (value: unknown) => (typeof value === "string" && value.trim() ? value : null);

/**
 * Each run's latest park, by run id; a later resume or end of the run clears it. The timeline
 * names a run by `step` and `attempt`, so an entry is matched to the run of `runs` with those that
 * had started by then. A rollover continues the stretch it interrupts and an `exited` park is a
 * session ended from its terminal, so neither is a park here (`api/services/waits.py`).
 */
export function parksFrom(
  entries: readonly TimelineEntry[],
  runs: readonly StepRun[],
): Map<number, ParkFacts> {
  const parks = new Map<number, ParkFacts>();
  const asked = new Map<number, string | null>();
  const runOf = (entry: TimelineEntry) => {
    const { step, attempt } = entry.details;
    let found: StepRun | null = null;
    for (const run of runs) {
      if (run.step_name !== step || run.attempt !== attempt) continue;
      if (!run.started_at || run.started_at > entry.created_at) continue;
      if (!found || run.id > found.id) found = run;
    }
    return found;
  };
  for (const entry of [...entries].sort((a, b) => a.id - b.id)) {
    const run = runOf(entry);
    if (!run) continue;
    switch (entry.type) {
      case "agent_idle":
        asked.set(run.id, text(entry.details.question));
        break;
      case "agent_active":
      case "agent_resumed":
        if (entry.type === "agent_resumed" && entry.details.via === "rollover") break;
        asked.delete(run.id);
        parks.delete(run.id);
        break;
      case "agent_interrupted":
        parks.set(run.id, {
          reason: "interrupted",
          at: entry.created_at,
          by: text(entry.details.by) ?? text(entry.details.actor),
          question: null,
        });
        break;
      case "agent_parked": {
        const reason = entry.details.reason ?? "idle";
        if (reason === "exited") {
          asked.delete(run.id);
          parks.delete(run.id);
          break;
        }
        if (reason !== "idle" && reason !== "ceiling") break;
        parks.set(run.id, {
          reason: reason === "idle" ? "parked" : "paused",
          at: entry.created_at,
          by: null,
          question: asked.get(run.id) ?? null,
        });
        break;
      }
      case "agent_completed":
      case "agent_failed":
      case "step_completed":
      case "step_forced":
        asked.delete(run.id);
        parks.delete(run.id);
        break;
    }
  }
  return parks;
}

export function sceneOf(
  ticket: TicketDetail,
  currentRuns: readonly StepRun[],
  parks: ReadonlyMap<number, ParkFacts>,
): Scene {
  const latest = latestRunAt(currentRuns, ticket.current_step);
  const park = latest ? parks.get(latest.id) : undefined;
  if (ticket.status === "exited") return "exited";
  if (ticket.status === "done") return "done";
  if (latest) {
    if (park?.reason === "parked" && park.question) return "waiting";
    if (latest.status === "running" || latest.status === "idle") return "running";
    if (latest.kind === "human_gate" && latest.status === "waiting") return "gate";
  }
  if (!latest) return "queued";
  if (ticket.status === "waiting_gate") return "gate";
  if (latest.status === "interrupted") {
    if (park?.reason === "paused" || ticket.park_reason === "ceiling") return "paused";
    if (park?.reason === "parked" || ticket.park_reason === "idle") return "parked";
    return "interrupted";
  }
  if (ticket.status === "blocked") return "blocked";
  if (latest.status === "failed" || latest.status === "timeout") return "failed";
  return "running";
}

/** What the ticket's agents have cost so far: each live attempt once, of every generation, a
 *  forced one at its real usage. A gate runs no agent. */
export function workspaceTotals(
  runs: readonly StepRun[],
  now: number = Date.now(),
): { input: number; output: number; cost: string | null; estimated: boolean; seconds: number } {
  let tenThousandths = 0;
  let priced = false;
  let estimated = false;
  let input = 0;
  let output = 0;
  let millis = 0;
  for (const run of runs) {
    if (run.kind !== "agent" || run.superseded_at !== null) continue;
    input += run.input_tokens ?? 0;
    output += run.output_tokens ?? 0;
    if (run.cost_usd !== null) {
      const amount = Number(run.cost_usd);
      if (Number.isFinite(amount)) {
        priced = true;
        tenThousandths += Math.round(amount * 10_000);
        if (run.cost_source === "estimated") estimated = true;
      }
    }
    if (run.started_at) {
      const end = run.ended_at ? new Date(run.ended_at).getTime() : now;
      millis += Math.max(0, end - new Date(run.started_at).getTime());
    }
  }
  // Kept to the hundredth of a cent, so a total under a cent still reads as one (`formatCost`).
  const cost = priced
    ? (tenThousandths / 10_000).toFixed(4).replace(/(\.\d\d\d*?)0+$/, "$1")
    : null;
  return { input, output, cost, estimated, seconds: millis / 1000 };
}
