import type { StepRun } from "../../api/types/tickets";
import type { ForgeHost } from "../../forge";
import { ConfirmPopup } from "../ui";
import { ForceComplete } from "./ForceComplete";
import type { ForceCompleteProps } from "./force";
import { type RedoOffer, RedoStep } from "./RedoStep";
import { RetryStep } from "./RetryStep";
import type { RetryOffer } from "./retry";

/**
 * A run's controls: Interrupt, Redo, Retry and Force complete, each offered only where the page
 * offers it for this run.
 *
 * Interrupt confirms in a popup anchored to its own button, the way Exit does in the page header
 * (decision 50): it stops work that is running and costs the reader a restart to undo.
 */
export function RunControls({
  run,
  onInterrupt,
  interrupting,
  retry,
  forceComplete,
  redo,
  forge,
}: {
  run: StepRun;
  onInterrupt?: (stepRunId: number) => void;
  interrupting?: boolean;
  retry?: RetryOffer;
  forceComplete?: ForceCompleteProps;
  redo?: RedoOffer;
  forge: ForgeHost;
}) {
  return (
    <>
      {/* Only a running or idle AGENT step can be interrupted: a check step's RUNNING row is
          the loop's own wait on observed state — there is no session to stop, and the API
          refuses the request with a 409. It stops the run and keeps its workspace, so it can
          be resumed. */}
      {(run.status === "running" || run.status === "idle") &&
        run.kind === "agent" &&
        onInterrupt && (
          <ConfirmPopup
            label="Interrupt"
            name="Interrupt step"
            title="Interrupt this step?"
            confirmLabel="Interrupt step"
            consequence="The agent stops and its workspace is kept. Resume continues the same session."
            triggerAppearance="warning"
            spacing="compact"
            // The run, not the ticket: a poll that ends this run under the reader closes a
            // confirmation nobody gave for a run that is no longer going.
            resetKey={`${run.id}-${run.status}`}
            isPending={interrupting}
            onConfirm={() => onInterrupt(run.id)}
          />
        )}
      {redo && (
        <RedoStep
          forge={forge}
          ticketId={redo.ticketId}
          projectId={redo.projectId}
          step={redo.step}
          label="Redo"
          resetKey={`${run.id}-${run.status}`}
        />
      )}
      {retry && <RetryStep {...retry} />}
      {forceComplete && <ForceComplete {...forceComplete} />}
    </>
  );
}

/** What the page offers on its runs, narrowed to the one run `RunControls` draws. */
export interface RunOffers {
  onInterrupt?: (stepRunId: number) => void;
  interrupting?: boolean;
  retry?: RetryOffer;
  forceComplete?: ForceCompleteProps;
  redo?: RedoOffer;
  forge: ForgeHost;
}

export function offersFor(offers: RunOffers, run: StepRun) {
  return {
    ...offers,
    retry: offers.retry?.run.id === run.id ? offers.retry : undefined,
    forceComplete: offers.forceComplete?.run.id === run.id ? offers.forceComplete : undefined,
    redo: offers.redo?.runId === run.id ? offers.redo : undefined,
  };
}
