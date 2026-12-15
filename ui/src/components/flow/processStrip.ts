import { type ProcessConfigLike, processGraphFromConfig } from "./processGraph";

/** What the folded process row shows: a breadcrumb of the steps, or a bar of attempts per step. */
export type StripMode = "steps" | "status";
export const STRIP_KEY = "sf-ui:ticket-process-strip";

export type StripSegment = "ok" | "failed" | "running" | "waiting" | "gate" | "empty";

const SEGMENT: Record<string, StripSegment> = {
  succeeded: "ok",
  approved: "ok",
  failed: "failed",
  timeout: "failed",
  cancelled: "failed",
  rejected: "failed",
  running: "running",
  idle: "waiting",
  interrupted: "waiting",
  waiting: "waiting",
};

/** One entry per step in the flow's order, each with a segment per attempt, oldest first. A step
 *  not reached yet has one empty segment. */
export function stripSegments(
  config: ProcessConfigLike,
  runs: ReadonlyArray<{ step_name: string; attempt: number; status: string; kind: string }>,
): {
  step: string;
  kind: "agent" | "gate" | "entry" | "end";
  segments: StripSegment[];
}[] {
  const graph = processGraphFromConfig(config);
  return [...graph.nodes]
    .sort((a, b) => a.column - b.column)
    .map((node) => {
      const kind =
        node.kind === "entry"
          ? "entry"
          : node.kind === "terminal"
            ? "end"
            : node.kind === "human_gate"
              ? "gate"
              : "agent";
      if (kind === "entry") return { step: node.label, kind, segments: ["ok"] };
      const attempts = runs
        .filter((run) => run.step_name === node.id)
        .sort((a, b) => a.attempt - b.attempt)
        .map(
          (run): StripSegment =>
            run.kind === "human_gate" && run.status === "waiting"
              ? "gate"
              : (SEGMENT[run.status] ?? "empty"),
        );
      return { step: node.label, kind, segments: attempts.length ? attempts : ["empty"] };
    });
}

export const parseStripMode = (stored: string | null): StripMode =>
  stored === "status" ? "status" : "steps";
export const serializeStripMode = (mode: StripMode) => mode;
