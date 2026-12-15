/**
 * The bar under the tabs: one line that says where the selected tab's attempt stands, the
 * switches between a step's attempts and between a run's views, and the run's controls, so a run
 * is acted on where it is read. The bar draws one button for the run's state — Interrupt while it
 * runs, Resume while it is parked, Retry once it failed — and keeps Redo and Force complete in
 * its More menu, each still behind its own confirmation.
 */

import { type ReactNode, type RefObject, useRef, useState } from "react";
import { useRunTerminal, useTerminalRequests } from "../../api/queries";
import type { StepRun } from "../../api/types/tickets";
import { ROLE_DOT, type Role } from "../../status";
import { useNow } from "../../useNow";
import { ForceComplete } from "../activity/ForceComplete";
import { RedoStep } from "../activity/RedoStep";
import { offersFor, RunControls, type RunOffers } from "../activity/RunControls";
import { isRunLive } from "../activity/runs";
import {
  Button,
  type ConfirmPopupHandle,
  cx,
  DropdownMenu,
  type Glyph,
  type MenuEntry,
  type MenuItem,
  PulseDot,
  SegmentedControl,
  showFlag,
  useActionFeedback,
} from "../ui";
import { slimStatus } from "./slimStatus";
import { ATTEMPT_ROLE, type AttemptRow } from "./stepGroups";
import type { ParkFacts, Scene } from "./workspaceScene";
import type { View } from "./workspaceTabs";

const VIEW_FACE: Record<View, { label: string; icon: Glyph }> = {
  transcript: { label: "Transcript", icon: "transcript" },
  terminal: { label: "Terminal", icon: "terminal" },
  audit: { label: "Audit log", icon: "log" },
  approval: { label: "Approval", icon: "approval" },
};

/** The bar's layout: the line, then whatever acts on what it describes, then More. */
export function WorkspaceSlimBar({
  dot,
  live = false,
  text,
  mono = false,
  before,
  children,
  menu = [],
  menuRef,
  onText,
}: {
  /** The status the line starts with; a doc's path has none. */
  dot?: Role;
  live?: boolean;
  text: string;
  mono?: boolean;
  /** Ahead of the line: the attempt switch. */
  before?: ReactNode;
  children?: ReactNode;
  menu?: MenuEntry[];
  /** Wraps the More button, for a confirmation that hangs from it. */
  menuRef?: RefObject<HTMLSpanElement | null>;
  /** Makes the line a press that opens what it cuts short. */
  onText?: () => void;
}) {
  return (
    <div className="flex min-h-9 shrink-0 flex-wrap items-center gap-x-3 gap-y-1 border-b border-default py-1 pr-2 pl-4 text-body-sm">
      {before}
      <p className="flex min-w-0 items-center gap-2 text-subtle">
        {dot && <PulseDot tone={ROLE_DOT[dot]} live={live} size="size-1.5" />}
        {onText ? (
          <Button appearance="link" spacing="compact" onClick={onText} className="min-w-0">
            <span className="truncate">{text}</span>
          </Button>
        ) : (
          <span className={cx("truncate", mono && "font-mono")}>{text}</span>
        )}
      </p>
      <div className="ml-auto flex flex-wrap items-center justify-end gap-2">
        {children}
        {menu.length > 0 && (
          <span ref={menuRef} className="flex">
            <DropdownMenu
              trigger={{
                label: "More",
                icon: "more",
                iconOnly: true,
                appearance: "ghost",
                spacing: "compact",
              }}
              items={menu}
            />
          </span>
        )}
      </div>
    </div>
  );
}

/** A step tab's bar, for the attempt it shows. */
export function WorkspaceStepBar({
  ticketId,
  run,
  attempts,
  scene,
  park,
  exitedAt,
  closedPull = null,
  view,
  views,
  onView,
  onRun,
  offers,
  menu,
  onOpenFailure,
}: {
  ticketId: number;
  run: StepRun;
  /** The step's attempts, latest first, as the Steps column lists them. */
  attempts: AttemptRow[];
  /** The ticket's scene when `run` is the attempt the ticket stands at, else null. */
  scene: Scene | null;
  park: ParkFacts | null;
  exitedAt: string | null;
  /** The waiting gate's pull request, named, when it was closed without a merge. */
  closedPull?: string | null;
  view: View;
  views: View[];
  onView: (view: View) => void;
  onRun: (runId: number) => void;
  /** What the page offers on its runs, or null where it offers nothing. */
  offers: RunOffers | null;
  menu: MenuEntry[];
  /** Opens the run's failure reason whole, in a doc tab. */
  onOpenFailure: () => void;
}) {
  const live = isRunLive(run);
  const now = useNow(live ? 1000 : 30_000, true);
  const tone = attempts.find((attempt) => attempt.run.id === run.id)?.tone ?? "set_aside";
  const shown = offers && offersFor(offers, run);
  const anchor = useRef<HTMLSpanElement>(null);
  const redo = useRef<ConfirmPopupHandle>(null);
  const force = useRef<{ open: () => void }>(null);
  const [redoing, setRedoing] = useState(false);
  const controls: MenuEntry[] = [
    ...(shown?.redo
      ? [
          {
            label: "Redo",
            icon: "undo" as const,
            unavailable: redoing ? "The redo is being sent" : undefined,
            onClick: () => redo.current?.arm(),
          },
        ]
      : []),
    ...(shown?.forceComplete
      ? [
          {
            label: "Force complete",
            icon: "check" as const,
            unavailable: shown.forceComplete.withheld ?? undefined,
            onClick: () => force.current?.open(),
          },
        ]
      : []),
  ];
  return (
    <WorkspaceSlimBar
      dot={ATTEMPT_ROLE[tone]}
      live={tone === "running" || tone === "waiting"}
      {...failureLine(slimStatus(run, scene, now, park, exitedAt, closedPull), run, onOpenFailure)}
      menu={controls.length > 0 ? [{ group: "Run", items: controls as MenuItem[] }, ...menu] : menu}
      menuRef={anchor}
      before={
        attempts.length > 1 && (
          <span className="flex items-center gap-2">
            <span className="text-subtlest">Attempt</span>
            <SegmentedControl
              label="Attempt"
              spacing="compact"
              value={String(run.id)}
              onChange={(id) => onRun(Number(id))}
              options={attempts.map((attempt) => ({
                value: String(attempt.run.id),
                label: `#${attempt.run.attempt}`,
                dot: ROLE_DOT[ATTEMPT_ROLE[attempt.tone]],
              }))}
            />
          </span>
        )
      }
    >
      {views.length > 1 && (
        <SegmentedControl
          label="View"
          spacing="compact"
          value={view}
          onChange={onView}
          options={views.map((value) => ({ value, ...VIEW_FACE[value] }))}
        />
      )}
      {scene !== null && PARKED.has(run.status) && <Resume run={run} ticketId={ticketId} />}
      {shown && <RunControls run={run} {...shown} redo={undefined} forceComplete={undefined} />}
      {shown?.redo && (
        <RedoStep
          forge={shown.forge}
          ticketId={shown.redo.ticketId}
          projectId={shown.redo.projectId}
          step={shown.redo.step}
          label="Redo"
          resetKey={`${run.id}-${run.status}`}
          handle={redo}
          anchorRef={anchor}
          onPending={setRedoing}
        />
      )}
      {shown?.forceComplete && <ForceComplete {...shown.forceComplete} handle={force} />}
    </WorkspaceSlimBar>
  );
}

const SHORT_REASON = 80;

/** The line with the run's failure reason: a short one inline, a long one a press that opens it
 *  whole (`FAILURE_REASON`). */
function failureLine(
  text: string,
  run: StepRun,
  open: () => void,
): { text: string; onText?: () => void } {
  const reason = run.failure_reason?.trim();
  if (!reason || isRunLive(run) || run.status === "succeeded" || run.status === "approved") {
    return { text };
  }
  if (reason.length <= SHORT_REASON && !reason.includes("\n"))
    return { text: `${text} · ${reason}` };
  return { text: `${text} · read why`, onText: open };
}

/** A run whose session may sit parked: interrupted, or idle or waiting at an idle park. */
const PARKED: ReadonlySet<string> = new Set(["interrupted", "waiting", "idle"]);

/**
 * Resume for a parked session, where the API says it can resume (`TerminalInfo.resumable`): the
 * same request the terminal's Open session makes, with no answer. A session parked at its
 * wall-clock ceiling resumes only from the dashboard (decision 56), so this is its way on.
 */
function Resume({ run, ticketId }: { run: StepRun; ticketId: number }) {
  const terminal = useRunTerminal(run.id);
  const { resume } = useTerminalRequests(run.id, ticketId);
  useActionFeedback(resume, { errorTitle: "Couldn't resume the session" });
  const info = terminal.data;
  if (!info?.parked || !(info.resumable || info.resume_pending)) return null;
  return (
    <Button
      appearance="primary"
      spacing="compact"
      isLoading={resume.isPending || info.resume_pending}
      onClick={() =>
        resume.mutate(null, {
          onSuccess: (result) => {
            if (result.status === "pending") {
              showFlag({ appearance: "info", title: "A resume was already requested" });
            }
          },
        })
      }
    >
      Resume
    </Button>
  );
}
