/**
 * The workspace's tabs, as the address holds them: `?tabs=review,build` (step names, and a doc tab
 * as `doc:<runId>:<path>`, each entry URL-encoded), `?tab=<TabId>`, `?run=<runId>` (the selected
 * step's attempt) and `?view=<View>`. The Ticket tab is always open and never in `tabs`.
 *
 * An address that names no tab follows the ticket: its tabs are `defaultTabs` of where the ticket
 * stands now. The first open, close or select writes the whole state, and the address holds from
 * then on. `?view=` is the reader's pick on the tab in sight and goes when another tab is
 * selected, so each tab opens on its own default view (`defaultView`) of the browser's choice.
 *
 * The links Factorial wrote before the workspace (`?output=`, `?terminal=`, `?preview=`, each a
 * run id) are read by `fromLegacy` and leave the address at the first write. An output or preview
 * link opens its step's Transcript: a run's outputs open as doc tabs of their own.
 *
 * A doc tab's path is a file the run declared, or `LIVE_PREVIEW` for the run's live preview,
 * which starts only once its tab is open.
 */

import { useState } from "react";
import { useRunInputs, useRunOutputs } from "../../api/queries";
import type { OutputEntry } from "../../api/types/requests";
import type { RunInput, StepRun } from "../../api/types/tickets";
import { useViewParams } from "../../searchParams";
import { usePersistentState } from "../../storage";
import { reviewButtonState, stepAwaitsReview } from "../activity/review";
import { type ProcessConfigLike, rerunStepOf } from "../flow";
import type { Scene } from "./workspaceScene";

export type TabId = "ticket" | `step:${string}` | `doc:${number}:${string}`;

export type View = "transcript" | "terminal" | "audit" | "approval";

/** The doc tab path of a run's live preview. A declared path cannot hold `:`, so no file's is it. */
export const LIVE_PREVIEW = ":preview";
/** The doc tab path of a run's failure reason, opened in full from its bar. */
export const FAILURE_REASON = ":failure";

/** A doc tab's name: the file's, or what a run's own tab holds. */
export function docName(path: string): string {
  if (path === LIVE_PREVIEW) return "Live preview";
  if (path === FAILURE_REASON) return "Failure reason";
  return path.split("/").at(-1) ?? path;
}

/** The view this browser last chose, for every ticket. A step without it shows its first view. */
export const VIEW_KEY = "sf-ui:ticket-view";

export interface WorkspaceTabs {
  /** Step tabs, then doc tabs, in the order they are drawn. */
  open: TabId[];
  selected: TabId | null;
  /** The attempt each step tab shows, by step name; a step not named shows its latest. */
  runFor: Record<string, number>;
  view: View;
}

const VIEWS: ReadonlySet<string> = new Set(["transcript", "terminal", "audit", "approval"]);
const isView = (value: string | null): value is View => value !== null && VIEWS.has(value);
const parseView = (stored: string | null): View => (isView(stored) ? stored : "transcript");
const serializeView = (view: View) => view;

export const stepTab = (step: string): TabId => `step:${step}`;
export const docTab = (runId: number, path: string): TabId => `doc:${runId}:${path}`;

/** A doc tab's run and path, or null for any other tab. */
export function docOf(id: TabId | null): { runId: number; path: string } | null {
  const match = id ? /^doc:(\d+):(.+)$/s.exec(id) : null;
  return match ? { runId: Number(match[1]), path: match[2] as string } : null;
}

/** The step a tab is about: a step tab's own, a doc tab's run's. */
export function stepOf(id: TabId | null, runs: readonly StepRun[]): string | null {
  if (id?.startsWith("step:")) return id.slice("step:".length);
  const doc = docOf(id);
  return doc ? (runs.find((run) => run.id === doc.runId)?.step_name ?? null) : null;
}

/** A step's latest attempt: the row the Steps column lists first. */
export function latestOf(runs: readonly StepRun[], step: string): StepRun | null {
  return runs.reduce<StepRun | null>(
    (best, run) =>
      run.step_name === step &&
      (!best || run.attempt > best.attempt || (run.attempt === best.attempt && run.id > best.id))
        ? run
        : best,
    null,
  );
}

/** The attempt a step's tab shows: the one chosen for it, else its latest. */
export function runOf(
  tabs: Pick<WorkspaceTabs, "runFor">,
  step: string,
  runs: readonly StepRun[],
): StepRun | null {
  const chosen = runs.find((run) => run.id === tabs.runFor[step] && run.step_name === step);
  return chosen ?? latestOf(runs, step);
}

const newest = (runs: readonly StepRun[]) =>
  runs.reduce<StepRun | null>((best, run) => (!best || run.id > best.id ? run : best), null);

/**
 * The tabs a ticket opens on. W, R and the other states of a step: the step the ticket's newest
 * run is at and the agent step that ran before it. G: the gate and the step it reviews, its
 * `onReject.rerunStep`, as the design opens `code_review_gate` beside `build`; a gate that reruns
 * nothing takes the agent step before it. Exited and done: the last step. No run yet: the Ticket
 * tab.
 */
export function defaultTabs(
  scene: Scene,
  currentRuns: readonly StepRun[],
  config: ProcessConfigLike | null,
): WorkspaceTabs {
  const tabs = (open: TabId[], selected: TabId): WorkspaceTabs => ({
    open,
    selected,
    runFor: {},
    view: "transcript",
  });
  const latest = newest(currentRuns);
  if (!latest) return tabs([], "ticket");
  const current = latest.step_name;
  if (scene === "exited" || scene === "done") return tabs([stepTab(current)], stepTab(current));
  const before = newest(
    currentRuns.filter((run) => run.kind === "agent" && run.step_name !== current),
  )?.step_name;
  const gate = config?.steps.find((step) => step.name === current && step.kind === "human_gate");
  const reviewed = gate && rerunStepOf(gate);
  const beside =
    reviewed && reviewed !== current && currentRuns.some((run) => run.step_name === reviewed)
      ? reviewed
      : before;
  return tabs(beside ? [stepTab(current), stepTab(beside)] : [stepTab(current)], stepTab(current));
}

/** What each link written before the workspace opens, in the order an address naming more than
 *  one is read. */
const LEGACY = [
  ["terminal", "terminal"],
  ["preview", "transcript"],
  ["output", "transcript"],
] as const satisfies readonly (readonly [string, View])[];

/** The step tab, attempt and view an old run link means, or null: no such link, or a run that is
 *  not among `runs`. */
export function fromLegacy(
  params: URLSearchParams,
  runs: readonly StepRun[],
): Partial<WorkspaceTabs> | null {
  for (const [name, view] of LEGACY) {
    const runId = Number(params.get(name));
    if (!Number.isInteger(runId) || runId <= 0) continue;
    const run = runs.find((candidate) => candidate.id === runId);
    if (!run) return null;
    const tab = stepTab(run.step_name);
    return { open: [tab], selected: tab, runFor: { [run.step_name]: run.id }, view };
  }
  return null;
}

/** `tabs` with `step`'s tab open, first when new, and selected, on `runId` when it is not the
 *  step's latest attempt: a tab on its latest follows the next one. */
export function openStepTab(
  tabs: WorkspaceTabs,
  step: string,
  runId: number | undefined,
  runs: readonly StepRun[],
): WorkspaceTabs {
  const tab = stepTab(step);
  const runFor = { ...tabs.runFor };
  if (runId !== undefined) {
    if (latestOf(runs, step)?.id === runId) delete runFor[step];
    else runFor[step] = runId;
  }
  return {
    ...tabs,
    open: tabs.open.includes(tab) ? tabs.open : [tab, ...tabs.open],
    selected: tab,
    runFor,
  };
}

/** `tabs` without `id`. Closing the selected step tab selects the first step tab left, else none;
 *  closing the selected doc tab returns to its step's tab when that is open. */
export function closeTab(tabs: WorkspaceTabs, id: TabId, runs: readonly StepRun[]): WorkspaceTabs {
  if (id === "ticket") return tabs;
  const open = tabs.open.filter((tab) => tab !== id);
  if (tabs.selected !== id) return { ...tabs, open };
  const step = docOf(id) ? stepOf(id, runs) : null;
  const home = step ? stepTab(step) : null;
  const selected =
    home && open.includes(home) ? home : (open.find((tab) => tab.startsWith("step:")) ?? null);
  return { ...tabs, open, selected };
}

/** The tabs an address names, or null when it names none. A tab of a step with no run, or of a
 *  run that is not the ticket's, is left out. */
function fromAddress(params: URLSearchParams, runs: readonly StepRun[]): WorkspaceTabs | null {
  if (!params.has("tabs") && !params.has("tab")) return null;
  const known = (tab: TabId): boolean => {
    const doc = docOf(tab);
    if (doc) return runs.some((run) => run.id === doc.runId);
    return tab.startsWith("step:") && latestOf(runs, tab.slice("step:".length)) !== null;
  };
  const open: TabId[] = [];
  for (const raw of (params.get("tabs") ?? "").split(",")) {
    if (!raw) continue;
    const name = decode(raw);
    const tab = (name.startsWith("doc:") ? name : stepTab(name)) as TabId;
    if (known(tab) && !open.includes(tab)) open.push(tab);
  }
  const named = params.get("tab") as TabId | null;
  let selected: TabId | null = null;
  if (named === "ticket") selected = "ticket";
  else if (named && known(named)) {
    selected = named;
    if (!open.includes(named)) open.unshift(named);
  }
  const step = stepOf(selected, runs);
  const runId = Number(params.get("run"));
  const pinned = step !== null && runs.some((run) => run.id === runId && run.step_name === step);
  return {
    open,
    selected,
    runFor: pinned && step ? { [step]: runId } : {},
    view: "transcript",
  };
}

function decode(raw: string): string {
  try {
    return decodeURIComponent(raw);
  } catch {
    return raw;
  }
}

const encodeTab = (tab: TabId) =>
  encodeURIComponent(tab.startsWith("step:") ? tab.slice("step:".length) : tab);

/** A run at its prompt, where a step that asks for a person's Approve waits for it. */
const atPrompt = (run: StepRun) =>
  run.status === "idle" || run.status === "interrupted" || run.status === "waiting";

/**
 * The view a run's tab opens on. A gate: Approval while it waits, until the reader picks another
 * view on that tab; otherwise Approval unless the choice is the Audit log. An agent
 * step whose postconditions call `request_approval()`, while its run waits at its prompt:
 * Approval, until the reader picks another view on that tab (`picked`). Otherwise the choice when
 * the run has it, else the Transcript.
 */
export function defaultView(
  run: StepRun,
  config: ProcessConfigLike | null,
  chosen: View,
  picked = false,
): View {
  if (run.kind === "human_gate") {
    if (run.status === "waiting" && !picked) return "approval";
    return chosen === "audit" ? "audit" : "approval";
  }
  const awaits = stepAwaitsReview(config, run.step_name);
  if (awaits && atPrompt(run) && !picked) return "approval";
  if (chosen === "approval") return awaits ? "approval" : "transcript";
  if (chosen === "terminal" && !(run.kind === "agent" && run.runtime_run_id)) return "transcript";
  return chosen;
}

/**
 * The views a run has, in the order its switch draws them. Terminal only for an agent run that
 * spawned; Approval for a gate, and for the latest attempt of a step that asks for an Approve
 * until the ticket leaves the step.
 */
export function viewsOf(
  run: StepRun,
  config: ProcessConfigLike | null,
  at: { latest: boolean },
): View[] {
  if (run.kind === "human_gate") return ["approval", "audit"];
  const offered =
    reviewButtonState(
      run,
      { review: undefined, ready: false, error: null },
      { awaitsReview: stepAwaitsReview(config, run.step_name), current: at.latest },
    ) !== "hidden";
  return [
    ...(offered ? (["approval"] as const) : []),
    "transcript",
    ...(run.kind === "agent" && run.runtime_run_id ? (["terminal"] as const) : []),
    "audit",
  ];
}

/** The view drawn for `run`: its default of the choice, when the run has it, else its first. */
export function shownView(
  run: StepRun,
  config: ProcessConfigLike | null,
  chosen: View,
  at: { picked: boolean; latest: boolean },
): View {
  const views = viewsOf(run, config, at);
  const wanted = defaultView(run, config, chosen, at.picked);
  if (views.includes(wanted)) return wanted;
  return run.kind === "human_gate" ? "approval" : "transcript";
}

/** What a doc tab's path names among its run's outputs and inputs, as far as they are read. */
export interface WorkspaceDoc {
  /** The declared file, when the run's step declares the path. */
  entry: OutputEntry | null;
  /** The words an input carries: a person's answer. No other doc's text is served. */
  text: string | null;
  /** The file on the forge. */
  forgeUrl: string | null;
  /** The signed link that serves a declared file, relative to the API. */
  pageUrl: string | null;
  isPending: boolean;
}

/** The doc path each input opens as. A run can be answered more than once, so each answer
 * after the first is numbered. */
export function inputDocs(items: readonly RunInput[]): { item: RunInput; path: string }[] {
  let answers = 0;
  return items.map((item) => {
    if (item.kind !== "answer") return { item, path: item.path ?? item.name };
    answers += 1;
    return { item, path: answers === 1 ? item.name : `${item.name} ${answers}` };
  });
}

export function useWorkspaceDoc(runId: number, path: string): WorkspaceDoc {
  const outputs = useRunOutputs(runId, false);
  const inputs = useRunInputs(runId, true);
  const entry = outputs.data?.entries.find((candidate) => candidate.path === path) ?? null;
  const changed = outputs.data?.changed_files.find((file) => file.path === path);
  const input = inputDocs(inputs.data?.items ?? []).find((doc) => doc.path === path)?.item;
  return {
    entry,
    text: input?.text ?? null,
    forgeUrl: entry?.github_url ?? changed?.github_url ?? input?.url ?? null,
    pageUrl: entry?.url ?? null,
    isPending: outputs.isPending || inputs.isPending,
  };
}

/** The view a step tab draws for `run`, and the views its switch offers. */
export function stepView(
  run: StepRun,
  config: ProcessConfigLike | null,
  tabs: Pick<WorkspaceTabs, "view"> & { picked: boolean },
  latest: boolean,
): { view: View; views: View[] } {
  return {
    view: shownView(run, config, tabs.view, { picked: tabs.picked, latest }),
    views: viewsOf(run, config, { latest }),
  };
}

export function useWorkspaceTabs(
  scene: Scene,
  runs: readonly StepRun[],
  config: ProcessConfigLike | null,
  /** The runs that say where the ticket stands, for its default tabs. */
  currentRuns: readonly StepRun[] = runs,
): WorkspaceTabs & {
  /** The reader picked `view` on the tab in sight, by the switch or a link. */
  picked: boolean;
  openStep(step: string, runId?: number): void;
  openDoc(runId: number, path: string): void;
  close(id: TabId): void;
  select(id: TabId): void;
  setRun(runId: number): void;
  setView(view: View): void;
} {
  const [params, update] = useViewParams();
  const [stored, setStored] = usePersistentState<View>(VIEW_KEY, parseView, serializeView);
  // The attempt each step tab was last on; the address holds only the selected step's.
  const [memory, setMemory] = useState<Record<string, number>>({});

  const legacy = fromLegacy(params, runs);
  const named = fromAddress(params, runs);
  const defaults = defaultTabs(scene, currentRuns, config);
  const base: WorkspaceTabs =
    legacy?.open && legacy.selected
      ? {
          ...defaults,
          open: [...legacy.open, ...defaults.open.filter((tab) => !legacy.open?.includes(tab))],
          selected: legacy.selected,
          runFor: legacy.runFor ?? {},
        }
      : (named ?? defaults);
  const asked = params.get("view");
  const picked = isView(asked) || legacy?.view !== undefined;
  const tabs: WorkspaceTabs = {
    ...base,
    runFor: { ...memory, ...base.runFor },
    view: isView(asked) ? asked : (legacy?.view ?? stored),
  };

  const write = (next: WorkspaceTabs, view: View | null) => {
    setMemory(next.runFor);
    const step = stepOf(next.selected, runs);
    const runId = step ? next.runFor[step] : undefined;
    update({
      tabs: next.open.map(encodeTab).join(","),
      tab: next.selected,
      run: runId ? String(runId) : null,
      view,
      output: null,
      terminal: null,
      preview: null,
    });
  };
  const kept = picked ? tabs.view : null;

  return {
    ...tabs,
    picked,
    openStep: (step, runId) => {
      const same = tabs.selected === stepTab(step);
      write(openStepTab(tabs, step, runId, runs), same ? kept : null);
    },
    openDoc: (runId, path) => {
      const tab = docTab(runId, path);
      write(
        { ...tabs, open: tabs.open.includes(tab) ? tabs.open : [...tabs.open, tab], selected: tab },
        null,
      );
    },
    close: (id) => write(closeTab(tabs, id, runs), tabs.selected === id ? null : kept),
    select: (id) => write({ ...tabs, selected: id }, tabs.selected === id ? kept : null),
    setRun: (runId) => {
      const step = stepOf(tabs.selected, runs);
      if (step) write(openStepTab(tabs, step, runId, runs), kept);
    },
    setView: (view) => {
      setStored(view);
      write(tabs, view);
    },
  };
}
