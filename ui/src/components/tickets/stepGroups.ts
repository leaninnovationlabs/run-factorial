import type { StepKind, StepRun } from "../../api/types/tickets";
import type { Role } from "../../status";
import type { ProcessConfigLike } from "../flow";
import type { ParkFacts, Scene } from "./workspaceScene";

export interface AttemptRow {
  run: StepRun;
  label: string;
  tone: "ok" | "failed" | "running" | "waiting" | "gate" | "set_aside";
  /** The run's input tokens against the ticket's largest attempt, 0..1. */
  tokenShare: number;
}

/** The role an attempt's tone is drawn in: its row, its tab's dot, its bar's dot. */
export const ATTEMPT_ROLE: Record<AttemptRow["tone"], Role> = {
  ok: "success",
  failed: "danger",
  running: "information",
  waiting: "warning",
  gate: "discovery",
  set_aside: "neutral",
};

export type StepBadge =
  | "Needs input"
  | "Running"
  | "Approve"
  | "Blocked"
  | "Interrupted"
  | "Parked"
  | "Paused"
  | "Failed";

export interface StepGroup {
  step: string;
  kind: StepKind;
  cost: string | null;
  badge: StepBadge | null;
  /** Latest first, every generation and set-aside run included. */
  attempts: AttemptRow[];
}

const FAILED = new Set(["failed", "timeout", "cancelled", "rejected"]);

const isGate = (run: StepRun) => run.kind === "human_gate";
const activity = (run: StepRun) => run.ended_at ?? run.started_at ?? run.created_at;
const currentGeneration = (runs: readonly StepRun[]) =>
  runs.reduce((top, run) => Math.max(top, run.generation), 0);
const isCurrent = (run: StepRun, generation: number) =>
  run.generation === generation && run.superseded_at === null;
const latestOf = (runs: readonly StepRun[]) =>
  runs.reduce<StepRun | null>(
    (best, run) =>
      !best ||
      activity(run) > activity(best) ||
      (activity(run) === activity(best) && run.id > best.id)
        ? run
        : best,
    null,
  );

function toneOf(run: StepRun, generation: number, parks: ReadonlyMap<number, ParkFacts>) {
  if (!isCurrent(run, generation)) return "set_aside";
  if (isGate(run) && run.status === "waiting") return "gate";
  if (run.status === "succeeded" || run.status === "approved") return "ok";
  if (FAILED.has(run.status)) return "failed";
  const park = parks.get(run.id);
  if (run.status === "interrupted" || run.status === "waiting") return "waiting";
  if (park?.reason === "parked" && park.question) return "waiting";
  return "running";
}

function badgeOf(run: StepRun, parks: ReadonlyMap<number, ParkFacts>): StepBadge | null {
  const park = parks.get(run.id);
  if (isGate(run)) return run.status === "waiting" ? "Approve" : null;
  if (park?.reason === "parked" && park.question) return "Needs input";
  if (run.status === "running" || run.status === "idle") return "Running";
  if (run.status === "interrupted") {
    if (park?.reason === "paused") return "Paused";
    if (park?.reason === "parked") return "Parked";
    return "Interrupted";
  }
  if (run.status === "failed" || run.status === "timeout") return "Failed";
  return null;
}

/** Each live attempt's cost once, as the header's total counts it (`workspaceTotals`). */
function costOf(runs: readonly StepRun[]): string | null {
  let tenThousandths = 0;
  let priced = false;
  for (const run of runs) {
    if (run.superseded_at !== null || run.cost_usd === null) continue;
    const amount = Number(run.cost_usd);
    if (!Number.isFinite(amount)) continue;
    priced = true;
    tenThousandths += Math.round(amount * 10_000);
  }
  return priced ? (tenThousandths / 10_000).toFixed(4) : null;
}

/** One group per reached step, the one with the latest activity first. */
export function stepGroups(
  runs: StepRun[],
  scene: Scene,
  parks: Map<number, ParkFacts>,
  generation: number = currentGeneration(runs),
  /** The waiting gate's pull request was closed without a merge: nothing to approve. */
  gatePullClosed = false,
): StepGroup[] {
  const largest = runs.reduce((top, run) => Math.max(top, run.input_tokens ?? 0), 0);
  const byStep = new Map<string, StepRun[]>();
  for (const run of runs) byStep.set(run.step_name, [...(byStep.get(run.step_name) ?? []), run]);
  const latestCurrent = latestOf(runs.filter((run) => isCurrent(run, generation)));

  const groups = [...byStep].map(([step, stepRuns]) => {
    const ordered = [...stepRuns].sort((a, b) => b.attempt - a.attempt || b.id - a.id);
    const current = latestOf(stepRuns.filter((run) => isCurrent(run, generation)));
    const gate = stepRuns.every(isGate);
    let badge = current ? badgeOf(current, parks) : null;
    if (current && current === latestCurrent && scene === "blocked") badge = "Blocked";
    if (badge === "Approve" && gatePullClosed) badge = null;
    return {
      latest: activity(latestOf(stepRuns) as StepRun),
      group: {
        step,
        kind: (current ?? (ordered[0] as StepRun)).kind,
        cost: gate ? null : costOf(stepRuns),
        badge,
        attempts: ordered.map(
          (run): AttemptRow => ({
            run,
            label: isGate(run) ? "Approval" : `Attempt ${run.attempt}`,
            tone: toneOf(run, generation, parks),
            tokenShare:
              isGate(run) || largest === 0 ? 0 : Math.max(0.03, (run.input_tokens ?? 0) / largest),
          }),
        ),
      },
    };
  });
  return groups
    .sort((a, b) => (a.latest < b.latest ? 1 : a.latest > b.latest ? -1 : 0))
    .map((g) => g.group);
}

export interface NextStep {
  step: string;
  kind: "agent" | "gate" | "action" | "check" | "end";
}

/** The steps the pinned config's `next` edges reach from the current step, breadth first, that
 *  rerun ones included: a rework loop walks them again. */
export function upNext(
  config: ProcessConfigLike,
  runs: StepRun[],
  generation: number = currentGeneration(runs),
): NextStep[] {
  const live = runs.filter((run) => isCurrent(run, generation));
  const from = latestOf(live)?.step_name ?? config.entry.step;
  const byName = new Map(config.steps.map((step) => [step.name, step]));
  const result: NextStep[] = [];
  const seen = new Set([from]);
  const queue = [from];
  while (queue.length) {
    const next = byName.get(queue.shift() as string)?.next;
    if (!next || seen.has(next)) continue;
    seen.add(next);
    if (next === config.terminal.step) {
      result.push({ step: next, kind: "end" });
      continue;
    }
    const step = byName.get(next);
    if (!step) continue;
    result.push({ step: next, kind: step.kind === "human_gate" ? "gate" : step.kind });
    queue.push(next);
  }
  return result;
}
