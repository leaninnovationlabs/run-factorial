import { type ReactNode, type RefObject, useEffect, useId, useMemo, useRef, useState } from "react";
import { useLocation } from "react-router-dom";
import { apiUrl, isNotFound } from "../../api/http";
import {
  useInterruptRun,
  useProject,
  useRefreshTicket,
  useTicket,
  useTicketGatePullRequest,
  useTicketIssue,
  useTicketProcess,
  useTimeline,
} from "../../api/queries";
import type { StepRun, TicketDetail } from "../../api/types/tickets";
import {
  type ForgeHost,
  forgeHost,
  forgeName,
  pullNoun,
  ticketHref,
  trackerHost,
} from "../../forge";
import { conditionOf, latestRunAt, latestRunStatusAt } from "../../status";
import { capitalized, ticketLabel } from "../../ticketKey";
import {
  type ForceOffer,
  forceOffer,
  nextNeeds,
  retryOffer,
  segmentsFrom,
  spawnsFrom,
} from "../activity";
import { gatePullNumber } from "../activity/links";
import { LivePreviewTab } from "../activity/PreviewPane";
import { gateReview } from "../activity/preview";
import type { RunOffers } from "../activity/RunControls";
import { stepAwaitsReview } from "../activity/review";
import { useAssistantIfAny } from "../assistant/AssistantProvider";
import { isProcessConfigLike, type ProcessConfigLike } from "../flow";
import { useLayoutWidths } from "../shell/LayoutWidths";
import {
  type ConfirmPopupHandle,
  cx,
  EmptyState,
  ErrorMessage,
  LinkButton,
  type MenuEntry,
  type MenuItem,
  panelId,
  ResizeEdge,
  SegmentedControl,
  Spinner,
  staleSince,
  tabId,
  useActionFeedback,
  usePageTitle,
} from "../ui";
import { isClosedUnmerged } from "./gatePull";
import { refreshNote } from "./refreshNote";
import { requestNote } from "./requestNote";
import { ticketSlimStatus } from "./slimStatus";
import { ATTEMPT_ROLE, type AttemptRow, stepGroups, upNext } from "./stepGroups";
import { TicketActions } from "./TicketActions";
import { TicketMessages } from "./TicketMessages";
import { WorkspaceApproval } from "./WorkspaceApproval";
import { WorkspaceHeader } from "./WorkspaceHeader";
import { WorkspacePanel } from "./WorkspacePanel";
import { WorkspaceProcess } from "./WorkspaceProcess";
import { WorkspaceSlimBar, WorkspaceStepBar } from "./WorkspaceSlimBar";
import { WorkspaceSteps } from "./WorkspaceSteps";
import { WorkspaceTabStrip } from "./WorkspaceTabStrip";
import { WorkspaceTicket } from "./WorkspaceTicket";
import { WorkspaceTicketFacts } from "./WorkspaceTicketFacts";
import { DocView, renderable, WorkspaceViews } from "./WorkspaceViews";
import {
  CENTRE_MIN,
  columnsFor,
  PANEL_DEFAULT,
  PANEL_MIN,
  STEPS_DEFAULT,
  STEPS_MIN,
} from "./workspaceColumns";
import {
  type ParkFacts,
  parksFrom,
  SCENE_LOZENGE,
  type Scene,
  sceneOf,
  workspaceTotals,
} from "./workspaceScene";
import {
  docName,
  docOf,
  FAILURE_REASON,
  LIVE_PREVIEW,
  latestOf,
  runOf,
  stepOf,
  stepView,
  useWorkspaceDoc,
  useWorkspaceTabs,
  type View,
} from "./workspaceTabs";

/** A press on a menu item that leaves the dashboard, as a link's `target="_blank"` does. */
const openOutside = (href: string) => window.open(href, "_blank", "noopener,noreferrer");

/** The ticket page: its header, the Steps column, a tab per step or document, and the side panel. */
export function TicketWorkspace({ ticketId }: { ticketId: number }) {
  const ticketQuery = useTicket(ticketId);
  const ticket = ticketQuery.data;
  const timeline = useTimeline(ticketId);
  const snapshot = useTicketProcess(ticketId, ticket?.process_version_id);
  const project = useProject(ticket?.project_id ?? 0);
  usePageTitle([ticket ? ticketLabel(ticket.external_key) : null, project.data?.name]);

  const entries = useMemo(() => timeline.data?.entries ?? [], [timeline.data]);
  const runs = useMemo(() => ticket?.step_runs ?? [], [ticket]);
  const generation = ticket?.generation;
  const currentRuns = useMemo(
    () => runs.filter((run) => run.generation === generation && !run.superseded_at),
    [runs, generation],
  );
  const parks = useMemo(() => parksFrom(entries, currentRuns), [entries, currentRuns]);
  const totals = useMemo(() => workspaceTotals(runs), [runs]);
  const segments = useMemo(() => segmentsFrom(entries, runs), [entries, runs]);
  const spawns = useMemo(() => spawnsFrom(entries), [entries]);
  const condition = ticket
    ? conditionOf({
        status: ticket.status,
        latestRunStatus: latestRunStatusAt(currentRuns, ticket.current_step),
        parkReason: ticket.park_reason,
        quarantined: ticket.quarantined_at !== null,
      })
    : null;
  const gatePull = useTicketGatePullRequest(ticketId, condition === "waiting_gate");
  // A disabled query keeps its last data, so a gate the ticket has left would still show it.
  const livePull = condition === "waiting_gate" ? gatePull.data : undefined;
  const interrupt = useInterruptRun(ticketId);
  useActionFeedback(interrupt, { errorTitle: "Couldn't interrupt the run" });
  const refresh = useRefreshTicket(ticketId);
  const refreshFeedback = useActionFeedback(refresh, { errorTitle: "Couldn't refresh the ticket" });
  const [menuOpen, setMenuOpen] = useState(false);
  /** A message's remedy arms the action under More actions, so there is one confirmation. */
  const [pendingArm, setPendingArm] = useState<RefObject<ConfirmPopupHandle | null> | null>(null);
  const armInMenu = (control: RefObject<ConfirmPopupHandle | null>) => {
    setMenuOpen(true);
    setPendingArm(() => control);
  };
  // The confirmation lives in the popup, which mounts its content only while open.
  useEffect(() => {
    if (!menuOpen || !pendingArm?.current) return;
    pendingArm.current.arm();
    setPendingArm(null);
  }, [menuOpen, pendingArm]);
  const requeueControl = useRef<ConfirmPopupHandle>(null);
  const redoControl = useRef<ConfirmPopupHandle>(null);
  const closeAndExitControl = useRef<ConfirmPopupHandle>(null);
  const pinnedConfig = useMemo(() => {
    const pinned = snapshot.data?.content;
    return isProcessConfigLike(pinned) ? pinned : null;
  }, [snapshot.data]);
  const scene: Scene = ticket ? sceneOf(ticket, currentRuns, parks) : "queued";
  const tabs = useWorkspaceTabs(scene, runs, pinnedConfig, currentRuns);
  const tabsId = useId();
  // The Ticket tab's line says the issue's own state, read live and only while that tab shows.
  const issue = useTicketIssue(ticketId, tabs.selected === "ticket");
  const assistant = useAssistantIfAny();
  const { pathname } = useLocation();

  // The attempt the ticket stands at: the one its scene describes and its controls act on.
  const standing = ticket
    ? (latestRunAt(currentRuns, ticket.current_step) ??
      currentRuns.reduce<StepRun | null>(
        (best, run) => (!best || run.id > best.id ? run : best),
        null,
      ))
    : null;
  /** The Force complete whose dialog is open, kept after the ticket moves on (`ForceCompleteProps`). */
  const [forceHeld, setForceHeld] = useState<ForceOffer | null>(null);
  const gatePrOpen = livePull?.state === "open";
  const offers = useMemo((): RunOffers | null => {
    if (!ticket) return null;
    // Withheld while quarantined, like exit: the run row stays RUNNING, so the button would
    // still draw, and the route 409s the request the loop cannot read.
    const quarantined = condition === "quarantined";
    const latest = latestRunAt(currentRuns, ticket.current_step);
    const retry = retryOffer(ticket, currentRuns, entries);
    // The held offer first: its dialog stays on its own run while an accept moves the ticket on.
    const forcing = forceHeld ?? forceOffer(ticket, condition, latest);
    return {
      forge: forgeHost(project.data?.ticket_source, project.data?.settings, project.data?.forge),
      onInterrupt: quarantined ? undefined : interrupt.mutate,
      interrupting: interrupt.isPending,
      retry: retry && !quarantined ? { ...retry, ticketId: ticket.id } : undefined,
      forceComplete: forcing
        ? {
            ...forcing,
            next: nextNeeds(pinnedConfig, forcing.run.step_name),
            prOpen: gatePrOpen,
            onOpenChange: (open) => setForceHeld(open ? forcing : null),
          }
        : undefined,
      // At a waiting gate a redo takes the step the gate reviews, offered under More actions; on
      // any other step, the step itself, offered with its latest attempt.
      redo:
        ticket.redo_target === ticket.current_step && latest
          ? {
              runId: latest.id,
              step: ticket.current_step,
              ticketId: ticket.id,
              projectId: ticket.project_id,
            }
          : undefined,
    };
  }, [
    ticket,
    condition,
    currentRuns,
    entries,
    forceHeld,
    pinnedConfig,
    gatePrOpen,
    interrupt.mutate,
    interrupt.isPending,
    project.data,
  ]);

  const widths = useLayoutWidths();
  const [panelWanted, setPanelWanted] = useState(true);
  // The toggle pressed while the panel did not fit; the dock opening takes the space back (§5.10).
  const [panelForced, setPanelForced] = useState(false);
  const docked = widths.dockWidth > 0;
  const [wasDocked, setWasDocked] = useState(docked);
  if (docked !== wasDocked) {
    setWasDocked(docked);
    if (docked) setPanelForced(false);
  }
  const columns = columnsFor({ ...widths, panelWanted, panelForced });

  if (isNotFound(ticketQuery.error)) {
    return (
      <EmptyState
        header={`Factorial can't find ticket ${ticketId}`}
        description="It may belong to a project that was removed, or the link is wrong."
        primaryAction={<LinkButton to="/projects">Back to projects</LinkButton>}
      />
    );
  }
  if (!ticket) {
    return ticketQuery.error ? (
      <ErrorMessage
        error={ticketQuery.error}
        title="Couldn't load this ticket"
        onRetry={() => ticketQuery.refetch()}
      />
    ) : (
      <Spinner label="Loading the ticket" />
    );
  }

  const forge = forgeHost(project.data?.ticket_source, project.data?.settings, project.data?.forge);
  const tracker = project.data ? trackerHost(project.data) : null;
  const redoTarget = condition === "waiting_gate" ? ticket.redo_target : null;
  const gateClosed = condition === "waiting_gate" && isClosedUnmerged(livePull);
  const closedPull = gateClosed && livePull ? `${pullNoun(forge)} #${livePull.number}` : null;

  const gateSteps = new Set(
    (pinnedConfig?.steps ?? [])
      .filter((step) => step.kind === "human_gate")
      .map((step) => step.name),
  );
  const ticketPull =
    livePull?.number != null
      ? String(livePull.number)
      : (entries
          .findLast((entry) => entry.details.pr_number != null)
          ?.details.pr_number?.toString() ?? null);
  const groups = stepGroups(runs, scene, parks, ticket.generation, gateClosed);
  const following =
    pinnedConfig && scene !== "done" ? upNext(pinnedConfig, runs, ticket.generation) : [];
  const centreRoom = (side: number) =>
    Math.max(side, widths.windowWidth - widths.navWidth - widths.dockWidth - CENTRE_MIN);

  const onStepTab = tabs.selected?.startsWith("step:") ?? false;
  const doc = docOf(tabs.selected);
  const shownStep = stepOf(tabs.selected, runs);
  const shownRun = shownStep ? runOf(tabs, shownStep, runs) : null;
  const attemptsOf = (step: string) => groups.find((group) => group.step === step)?.attempts ?? [];
  const onTicketTab = tabs.selected === "ticket";
  const ticketUrl = ticketHref(ticket.external_key, tracker);
  const pointed = shownRun && {
    label: `${ticketLabel(ticket.external_key)} ${shownRun.step_name}, run ${shownRun.id}`,
    text: `The ${shownRun.step_name} step of ticket ${ticketLabel(ticket.external_key)}, run ${shownRun.id}.`,
    page: pathname,
  };
  const pointEntry = pointed
    ? assistant?.pointEntry("Ask the assistant about this run", () => pointed)
    : null;
  const stepMenu: MenuEntry[] = pointEntry ? [pointEntry] : [];
  const panelRun = doc ? (runs.find((run) => run.id === doc.runId) ?? null) : shownRun;
  const entriesOf = (run: StepRun) =>
    segments.find((segment) => segment.run?.id === run.id)?.entries ?? [];
  const review = gateReview(pinnedConfig, ticket, currentRuns);
  const pullOf = (run: StepRun): string | null => {
    if (review?.run.id === run.id) return gatePullNumber(livePull?.number, entries, review.gate);
    const named = entriesOf(run).find((entry) => entry.details.pr_number != null);
    if (run.kind !== "human_gate") return named ? String(named.details.pr_number) : null;
    if (standing?.id === run.id && scene === "gate") {
      return gatePullNumber(livePull?.number, entries, run.step_name);
    }
    return named ? String(named.details.pr_number) : null;
  };
  return (
    <div
      className={cx(
        "flex min-h-0 flex-col overflow-hidden rounded-md border border-default bg-surface",
        !columns.stacked && "h-full",
      )}
    >
      <WorkspaceHeader
        ticket={ticket}
        scene={scene}
        totals={totals}
        note={refreshNote(refresh, refreshFeedback.slow)}
        staleSince={staleSince(ticketQuery)}
        menuOpen={menuOpen}
        onMenuOpen={setMenuOpen}
        actions={
          <TicketActions
            ticket={ticket}
            condition={condition}
            tracker={tracker}
            forge={forge}
            failing={(ticket.consecutive_failures ?? 0) > 0}
            refresh={refresh}
            interruptNote={requestNote("interrupt", interrupt.data)}
            interruptError={interrupt.error}
            requeueControl={requeueControl}
            retryOffered={retryOffer(ticket, currentRuns, entries) !== null}
            redoTarget={redoTarget}
            redoControl={redoControl}
            gateClosed={gateClosed}
            closeAndExitControl={closeAndExitControl}
          />
        }
      />
      <TicketMessages
        ticket={ticket}
        condition={condition}
        failing={(ticket.consecutive_failures ?? 0) > 0}
        gatePr={gatePullNumber(livePull?.number, entries, ticket.current_step)}
        gatePrHref={livePull?.url}
        repo={project.data?.github_repo}
        tracker={tracker}
        forge={forge}
        onRequeue={() => armInMenu(requeueControl)}
        gateClosed={gateClosed}
        onCloseAndExit={gateClosed ? () => armInMenu(closeAndExitControl) : undefined}
        redo={redoTarget ? { step: redoTarget, onRedo: () => armInMenu(redoControl) } : null}
        className="border-b border-default px-4 py-2"
      />
      {pinnedConfig && (
        <WorkspaceProcess
          config={pinnedConfig}
          process={snapshot.data}
          runs={currentRuns}
          currentStep={ticket.current_step}
          scene={scene}
          selectedStep={onStepTab ? shownStep : null}
          onSelect={(step) => {
            if (latestOf(runs, step)) tabs.openStep(step);
          }}
        />
      )}
      <div className={columns.stacked ? "flex flex-col" : "relative flex min-h-0 flex-1"}>
        <aside
          aria-label="Steps"
          style={columns.stacked ? undefined : { width: columns.stepsWidth }}
          className={
            columns.stacked
              ? "max-h-[420px] overflow-y-auto border-b border-default bg-surface-sunken"
              : "relative shrink-0 overflow-x-hidden overflow-y-auto border-r border-default bg-surface-sunken"
          }
        >
          <div className="flex h-10 items-baseline gap-2 px-3 pt-3">
            <h2 className="text-body font-semibold">Steps</h2>
            <span className="text-body-sm text-subtlest">latest first</span>
          </div>
          <WorkspaceSteps
            groups={groups}
            next={following}
            selected={
              onStepTab && shownStep && shownRun ? { step: shownStep, runId: shownRun.id } : null
            }
            onOpen={tabs.openStep}
          />
          {!columns.stacked && (
            <ResizeEdge
              side="right"
              label="Resize the steps"
              value={columns.stepsWidth}
              min={STEPS_MIN}
              max={
                centreRoom(STEPS_MIN) -
                (columns.panelShown && !columns.overDock ? columns.panelWidth : 0)
              }
              onChange={(width) => widths.setStepsWidth(width)}
              onReset={() => widths.setStepsWidth(STEPS_DEFAULT)}
            />
          )}
        </aside>
        <section
          aria-label="Workspace"
          className={cx("flex min-w-0 flex-1 flex-col", columns.stacked && "h-[80dvh]")}
        >
          <WorkspaceTabStrip
            id={tabsId}
            open={tabs.open}
            selected={tabs.selected}
            stepRole={(step) => ATTEMPT_ROLE[attemptsOf(step)[0]?.tone ?? "set_aside"]}
            onSelect={tabs.select}
            onClose={tabs.close}
            panel={{
              shown: columns.panelShown,
              label: `${columns.panelShown ? "Hide" : "Show"} ${
                onTicketTab ? "ticket details" : "inputs and outputs"
              }`,
              onToggle: () => {
                setPanelWanted(!columns.panelShown);
                setPanelForced(!columns.panelShown);
              },
            }}
          />
          {tabs.selected === null ? (
            <p className="flex flex-1 items-center justify-center p-6 text-body text-subtle">
              Pick a step on the left.
            </p>
          ) : (
            <div
              role="tabpanel"
              id={panelId(tabsId, tabs.selected)}
              aria-labelledby={tabId(tabsId, tabs.selected)}
              className="flex min-h-0 flex-1 flex-col"
            >
              {onTicketTab ? (
                <>
                  <WorkspaceSlimBar
                    dot={SCENE_LOZENGE[scene].role}
                    text={ticketSlimStatus(ticket, scene, Date.now(), {
                      noun: capitalized(tracker?.ticket_noun ?? "issue"),
                      repo: project.data?.github_repo ?? null,
                      state: issue.data?.state ?? null,
                    })}
                    menu={
                      ticketUrl
                        ? [
                            {
                              label: `Open on ${tracker?.name ?? forgeName(forge)}`,
                              icon: "link-external",
                              onClick: () => openOutside(ticketUrl),
                            },
                          ]
                        : []
                    }
                  />
                  <WorkspaceTicket
                    ticket={ticket}
                    scene={scene}
                    tracker={tracker}
                    forge={forge}
                    entries={entries}
                    gateSteps={gateSteps}
                  />
                </>
              ) : doc ? (
                <DocTab
                  key={tabs.selected}
                  runId={doc.runId}
                  path={doc.path}
                  runs={runs}
                  forge={forge}
                />
              ) : (
                shownRun && (
                  <StepTab
                    key={shownRun.step_name}
                    ticket={ticket}
                    run={shownRun}
                    attempts={attemptsOf(shownRun.step_name)}
                    latest={latestOf(runs, shownRun.step_name)?.id === shownRun.id}
                    scene={standing?.id === shownRun.id ? scene : null}
                    closedPull={standing?.id === shownRun.id ? closedPull : null}
                    park={parks.get(shownRun.id) ?? null}
                    config={pinnedConfig}
                    tabs={tabs}
                    offers={offers}
                    menu={stepMenu}
                    body={(view) => (
                      <WorkspaceViews
                        ticketId={ticket.id}
                        run={shownRun}
                        view={view}
                        latest={latestOf(runs, shownRun.step_name)}
                        asking={standing?.id === shownRun.id && scene === "waiting"}
                        awaitsReview={stepAwaitsReview(pinnedConfig, shownRun.step_name)}
                        entries={entriesOf(shownRun)}
                        timeline={entries}
                        spawn={
                          shownRun.runtime_run_id ? spawns.get(shownRun.runtime_run_id) : undefined
                        }
                        repo={project.data?.github_repo}
                        forge={forge}
                        tracker={tracker}
                        approval={
                          <WorkspaceApproval
                            ticket={ticket}
                            step={shownRun.step_name}
                            run={shownRun}
                            config={pinnedConfig}
                            runs={currentRuns}
                            entries={entries}
                            forge={forge}
                          />
                        }
                        onSelectRun={tabs.setRun}
                        onAnswer={() => {
                          setPanelWanted(true);
                          setPanelForced(true);
                          requestAnimationFrame(() =>
                            document.getElementById("workspace-answer")?.focus(),
                          );
                        }}
                      />
                    )}
                  />
                )
              )}
            </div>
          )}
        </section>
        {columns.panelShown && (
          <aside
            aria-label={onTicketTab ? "Ticket details" : "Inputs and outputs"}
            style={
              columns.stacked
                ? undefined
                : { width: columns.overDock ? widths.dockWidth : columns.panelWidth }
            }
            className={
              columns.stacked
                ? "border-t border-default"
                : columns.overDock
                  ? "fixed top-12 bottom-0 right-0 z-card overflow-x-hidden overflow-y-auto border-l border-default bg-surface shadow-overlay"
                  : "relative shrink-0 overflow-x-hidden overflow-y-auto border-l border-default"
            }
          >
            {onTicketTab ? (
              <WorkspaceTicketFacts
                ticket={ticket}
                scene={scene}
                standing={standing}
                pull={ticketPull}
                gatePull={livePull}
                process={snapshot.data}
                forge={forge}
                tracker={tracker}
                gateSteps={gateSteps}
              />
            ) : (
              panelRun && (
                <WorkspacePanel
                  ticketId={ticket.id}
                  run={panelRun}
                  scene={standing?.id === panelRun.id ? scene : null}
                  park={parks.get(panelRun.id) ?? null}
                  config={pinnedConfig}
                  latest={latestOf(runs, panelRun.step_name)?.id === panelRun.id}
                  pull={pullOf(panelRun)}
                  pullClosed={gateClosed && standing?.id === panelRun.id}
                  repo={project.data?.github_repo}
                  forge={forge}
                  selectedDoc={doc}
                  openDoc={tabs.openDoc}
                />
              )
            )}
            {!columns.stacked && !columns.overDock && (
              <ResizeEdge
                side="left"
                label="Resize the side panel"
                value={columns.panelWidth}
                min={PANEL_MIN}
                max={Math.max(PANEL_MIN, centreRoom(PANEL_MIN) - columns.stepsWidth)}
                onChange={(width) => widths.setPanelWidth(width)}
                onReset={() => widths.setPanelWidth(PANEL_DEFAULT)}
              />
            )}
          </aside>
        )}
      </div>
    </div>
  );
}

/** A step tab: its attempt's bar, then the view the bar's switch chose. */
function StepTab({
  ticket,
  run,
  attempts,
  latest,
  scene,
  closedPull,
  park,
  config,
  tabs,
  offers,
  menu,
  body,
}: {
  ticket: TicketDetail;
  run: StepRun;
  attempts: AttemptRow[];
  /** `run` is its step's latest attempt. */
  latest: boolean;
  scene: Scene | null;
  closedPull: string | null;
  park: ParkFacts | null;
  config: ProcessConfigLike | null;
  tabs: ReturnType<typeof useWorkspaceTabs>;
  offers: RunOffers | null;
  menu: MenuEntry[];
  body: (view: View) => ReactNode;
}) {
  const { view, views } = stepView(run, config, tabs, latest);
  return (
    <>
      <WorkspaceStepBar
        ticketId={ticket.id}
        run={run}
        attempts={attempts}
        scene={scene}
        park={park}
        exitedAt={ticket.closed_at}
        closedPull={closedPull}
        view={view}
        views={views}
        onView={tabs.setView}
        onRun={tabs.setRun}
        offers={offers}
        menu={menu}
        onOpenFailure={() => tabs.openDoc(run.id, FAILURE_REASON)}
      />
      {body(view)}
    </>
  );
}

/** A doc tab: its bar, with the ways out to the file, then the file; or the run's live preview. */
function DocTab({
  runId,
  path,
  runs,
  forge,
}: {
  runId: number;
  path: string;
  runs: readonly StepRun[];
  forge: ForgeHost;
}) {
  const run = runs.find((candidate) => candidate.id === runId);
  if (path === FAILURE_REASON) {
    return run ? (
      <>
        <WorkspaceSlimBar text={`${docName(path)} · ${run.step_name} #${run.attempt}`} />
        <pre className="min-h-0 flex-1 overflow-auto p-4 font-mono text-body-sm whitespace-pre-wrap break-words text-default">
          {run.failure_reason ?? ""}
        </pre>
      </>
    ) : null;
  }
  if (path === LIVE_PREVIEW) {
    return run ? (
      <>
        <WorkspaceSlimBar text={`Live preview · ${run.step_name} #${run.attempt}`} />
        <LivePreviewTab
          run={run}
          forge={forge}
          autoStart={latestOf(runs, run.step_name)?.id === run.id}
        />
      </>
    ) : null;
  }
  return <FileTab runId={runId} path={path} forge={forge} />;
}

function FileTab({ runId, path, forge }: { runId: number; path: string; forge: ForgeHost }) {
  const [source, setSource] = useState(false);
  const doc = useWorkspaceDoc(runId, path);
  const { pageUrl, forgeUrl } = doc;
  const menu: MenuItem[] = [];
  if (pageUrl && /\.(html?|md)$/i.test(path)) {
    menu.push({
      label: "Open in new tab",
      icon: "link-external",
      onClick: () => openOutside(apiUrl(pageUrl)),
    });
  }
  if (forgeUrl) {
    menu.push({
      label: `Open on ${forgeName(forge)}`,
      icon: "link-external",
      onClick: () => openOutside(forgeUrl),
    });
  }
  return (
    <>
      <WorkspaceSlimBar text={path} mono menu={menu}>
        {renderable(path) && (
          <SegmentedControl
            label="Show"
            spacing="compact"
            value={source ? "source" : "rendered"}
            onChange={(value) => setSource(value === "source")}
            options={[
              { value: "rendered", label: "Rendered" },
              { value: "source", label: "Source" },
            ]}
          />
        )}
      </WorkspaceSlimBar>
      <DocView runId={runId} path={path} source={source} forge={forge} />
    </>
  );
}
