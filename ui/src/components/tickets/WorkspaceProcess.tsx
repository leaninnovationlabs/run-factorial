import { Fragment, useId, useMemo, useState } from "react";
import type { StepRun } from "../../api/types/tickets";
import { shortSha } from "../../format";
import { ROLE_DOT, type Role } from "../../status";
import { usePersistentState } from "../../storage";
import {
  ENTRY_NODE_ID,
  nodeTones,
  type ProcessConfigLike,
  ProcessFlowGraph,
  parseStripMode,
  STRIP_KEY,
  type StripMode,
  type StripSegment,
  serializeStripMode,
  stripSegments,
  visitedNodeIds,
} from "../flow";
import { cx, Disclosure, Icon, Pressable, PulseDot, SegmentedControl } from "../ui";
import type { Scene } from "./workspaceScene";

const SEGMENT_ROLE: Record<Exclude<StripSegment, "empty">, Role> = {
  ok: "neutral",
  failed: "danger",
  running: "information",
  waiting: "warning",
  gate: "discovery",
};

const CURRENT_ROLE: Partial<Record<Scene, Role>> = {
  waiting: "warning",
  parked: "warning",
  paused: "warning",
  interrupted: "warning",
  gate: "discovery",
  running: "information",
  blocked: "danger",
  failed: "danger",
};

/**
 * The process row: the pinned graph, open by default, which folds to a breadcrumb of the steps or
 * a bar of attempts per step, whichever this browser last chose.
 */
export function WorkspaceProcess({
  config,
  process,
  runs,
  currentStep,
  scene,
  selectedStep,
  onSelect,
}: {
  config: ProcessConfigLike;
  process: { process_key: string; source_commit_sha: string } | undefined;
  /** The current generation's runs. */
  runs: readonly StepRun[];
  currentStep: string;
  scene: Scene;
  /** The step the reticle marks; null while no step tab is selected. */
  selectedStep: string | null;
  onSelect: (step: string) => void;
}) {
  const [open, setOpen] = useState(true);
  const [mode, setMode] = usePersistentState<StripMode>(
    STRIP_KEY,
    parseStripMode,
    serializeStripMode,
  );
  const regionId = useId();
  const visited = useMemo(() => visitedNodeIds(runs, currentStep), [runs, currentStep]);
  const tones = useMemo(() => nodeTones(runs), [runs]);
  const counts = useMemo(() => {
    const byStep: Record<string, string> = {};
    const tally = new Map<string, { ok: number; all: number }>();
    for (const run of runs) {
      const was = tally.get(run.step_name) ?? { ok: 0, all: 0 };
      was.all += 1;
      if (run.status === "succeeded" || run.status === "approved") was.ok += 1;
      tally.set(run.step_name, was);
    }
    for (const [step, { ok, all }] of tally) byStep[step] = all > 1 ? `${ok}/${all}` : String(all);
    return byStep;
  }, [runs]);
  const failed = useMemo(
    () =>
      new Set(
        runs
          .filter((run) => ["failed", "timeout", "rejected"].includes(run.status))
          .map((run) => run.step_name),
      ),
    [runs],
  );
  const strip = useMemo(() => stripSegments(config, runs), [config, runs]);
  const currentTone =
    scene === "running"
      ? "information"
      : scene === "waiting" || scene === "gate" || scene === "parked"
        ? "warning"
        : undefined;
  const select = (step: string) => {
    if (step !== ENTRY_NODE_ID && visited.has(step)) onSelect(step);
  };

  return (
    <section data-assist-anchor="ticket.graph" className="border-b border-default bg-surface">
      <div className="flex min-h-8 flex-wrap items-center gap-2 px-3 py-0.5">
        <Disclosure open={open} onToggle={() => setOpen(!open)} controls={regionId}>
          <span className="font-semibold">Process</span>
        </Disclosure>
        {open && process && (
          <span className="text-body-sm text-subtlest">
            {process.process_key} · {shortSha(process.source_commit_sha)}
          </span>
        )}
        {!open && mode === "steps" && (
          <nav aria-label="Process steps" className="flex min-w-0 flex-wrap items-center gap-1">
            {strip.map((step, index) => {
              const id = step.kind === "entry" ? ENTRY_NODE_ID : step.step;
              const reached = visited.has(id);
              const current = step.step === currentStep;
              const role = current ? (CURRENT_ROLE[scene] ?? "neutral") : null;
              return (
                <Fragment key={step.step}>
                  {index > 0 && (
                    <Icon glyph="chevron-right" size="small" className="text-subtlest" />
                  )}
                  <Pressable
                    appearance="subtle"
                    isSelected={current}
                    aria-disabled={!reached || step.kind === "entry"}
                    onClick={() => select(id)}
                    className={cx(
                      "flex items-center gap-1 rounded-sm px-1.5 font-mono text-body-sm",
                      current && "bg-neutral font-semibold",
                      !reached && "text-subtlest",
                    )}
                  >
                    <PulseDot
                      tone={
                        role ? ROLE_DOT[role] : reached ? "bg-neutral-bold" : "bg-chart-neutral"
                      }
                      live={current && (scene === "waiting" || scene === "running")}
                    />
                    {step.step}
                    {counts[step.step] && (
                      <span className="text-subtlest">{counts[step.step]}</span>
                    )}
                  </Pressable>
                </Fragment>
              );
            })}
          </nav>
        )}
        {!open && mode === "status" && (
          <nav aria-label="Process status" className="flex min-w-0 flex-1 gap-1">
            {strip.map((step) => {
              const id = step.kind === "entry" ? ENTRY_NODE_ID : step.step;
              const attempts = step.segments.filter((s) => s !== "empty").length;
              return (
                <Pressable
                  key={step.step}
                  appearance="subtle"
                  aria-label={attempts > 1 ? `${step.step}, ${attempts} attempts` : step.step}
                  aria-disabled={!visited.has(id) || step.kind === "entry"}
                  onClick={() => select(id)}
                  className="flex h-6 min-w-0 flex-1 items-center gap-0.5 rounded-sm px-0.5"
                >
                  {step.segments.map((segment, index) => (
                    <span
                      // Attempts never reorder.
                      // biome-ignore lint/suspicious/noArrayIndexKey: one per attempt, in order
                      key={index}
                      className={cx(
                        "h-2 flex-1 rounded-xs",
                        segment === "empty"
                          ? "border border-default"
                          : ROLE_DOT[SEGMENT_ROLE[segment]],
                        (segment === "waiting" || segment === "running") &&
                          "motion-safe:animate-pulse",
                      )}
                    />
                  ))}
                </Pressable>
              );
            })}
          </nav>
        )}
        {!open && (
          <div className="ml-auto">
            <SegmentedControl
              label="Minimized process shows"
              spacing="compact"
              value={mode}
              onChange={setMode}
              options={[
                { value: "steps", label: "Show the steps", icon: "process-steps" },
                { value: "status", label: "Show the status only", icon: "process-status" },
              ]}
            />
          </div>
        )}
      </div>
      <div id={regionId} hidden={!open}>
        {open && (
          <ProcessFlowGraph
            config={config}
            compact
            currentId={currentStep}
            currentBlinks={scene !== "done" && scene !== "exited"}
            currentRunning={scene === "running"}
            currentTone={currentTone}
            visitedIds={visited}
            nodeTones={tones}
            counts={counts}
            failedIds={failed}
            reticleId={selectedStep}
            onSelect={(id) => id && select(id)}
          />
        )}
      </div>
    </section>
  );
}
