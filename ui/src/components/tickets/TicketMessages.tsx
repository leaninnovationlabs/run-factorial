import { useTicketIssue } from "../../api/queries";
import type { TrackerDisplay } from "../../api/types/projects";
import type { StepRun, TicketDetail } from "../../api/types/tickets";
import { type ForgeHost, forgeName, pullHref, pullNoun, ticketHref } from "../../forge";
import { plural, resetDateText, resetText } from "../../format";
import type { TicketCondition } from "../../status";
import { capitalized, ticketLabel } from "../../ticketKey";
import { Code, cx, SectionMessage } from "../ui";
import { GateConflict } from "./GateConflict";

/**
 * What the ticket's state asks of the reader, each as one message with its way forward: a
 * quarantined ticket and how to requeue it, a ticket whose passes are failing, an exited ticket
 * whose issue is closed, a gate waiting on a pull request, with its step's preview and Request
 * changes, a gate held because its pull request closed, with Close and exit, a session
 * waiting on an answer, and a step waiting for a person's Approve, with the ways to its work.
 *
 * The first three are about the ticket; the rest are about the step it waits at, which the page
 * draws in that step's block (`scope`).
 */
export function TicketMessages({
  ticket,
  condition,
  failing,
  gatePr,
  gatePrHref,
  repo,
  tracker,
  forge,
  onRequeue,
  onOpenTerminal,
  review,
  gateRun = null,
  gateClosed = false,
  onCloseAndExit,
  awaitingReview = null,
  scope,
  className,
}: {
  ticket: TicketDetail;
  condition: TicketCondition | null;
  failing: boolean;
  gatePr: string | null;
  /** When the API observed the MR/PR directly, use its URL instead of synthesizing one. */
  gatePrHref?: string | null;
  repo: string | undefined;
  tracker: TrackerDisplay | null;
  forge: ForgeHost;
  onRequeue: () => void;
  /** Opens the parked run's terminal, where Resume is. */
  onOpenTerminal?: () => void;
  /** What the waiting gate can be asked from here: its step's preview, sending the work back, and
   *  redoing the step it reviews (`redoStep`), which arms the header's Redo. */
  review?: {
    onOpenPreview?: () => void;
    onRequestChanges: () => void;
    onRedo?: () => void;
    redoStep?: string;
  } | null;
  /** The waiting gate run, whose pull request may conflict with or lag its target. */
  gateRun?: StepRun | null;
  /** The gate's pull request closed without a merge, so the gate holds (decision 79). */
  gateClosed?: boolean;
  /** Arms the header's Close and exit, so there is one confirmation. */
  onCloseAndExit?: () => void;
  /** The current run waits at its prompt for a person's Approve, which its drawer holds, with a
   *  commit this run pushed and a press that would be accepted. Without one, a parked run gets the Waiting for you message. */
  awaitingReview?: {
    step: string;
    /** Opens the step's Files or Preview, when it has one. */
    openWork?: { text: "Open files" | "Open preview"; onClick: () => void };
    onOpenTerminal: () => void;
  } | null;
  /** Only the messages about the ticket, or only those about the step it waits at; absent, both. */
  scope?: "ticket" | "step";
  /** Layout only. */
  className?: string;
}) {
  const exited = condition === "exited";
  const host = forgeName(forge);
  const ticketWide = scope !== "step";
  const stepWide = scope !== "ticket";
  const issue = useTicketIssue(ticket.id, exited && ticketWide);
  const messages = [];
  if (ticketWide && condition === "quarantined") {
    messages.push(
      <SectionMessage
        key="quarantined"
        appearance="error"
        title="Stopped after repeated errors"
        actions={[{ text: "Requeue ticket", onClick: onRequeue }]}
      >
        Factorial stopped working on this ticket after repeated errors. Find the latest error in
        Activity, fix it, then press Requeue ticket.
      </SectionMessage>,
    );
  } else if (ticketWide && failing && condition !== "done") {
    messages.push(
      <SectionMessage key="failing" appearance="warning" title="Couldn't check the ticket">
        Factorial couldn't read this ticket's latest state. It keeps trying, and you don't need to
        do anything yet.
      </SectionMessage>,
    );
  }
  const wait = ticketWide ? ticket.sandbox_wait : null;
  if (wait) {
    const open =
      wait.runtime_id === null
        ? undefined
        : [{ text: "Open the runtime", to: `/runtimes/${wait.runtime}` }];
    const isBilling = wait.scope === "billing";
    const isCredit = wait.scope === "credit";
    const monthReset = resetDateText(wait.resets_at);
    const unavailable = wait.limit === 0;
    const isCompute = wait.scope === "compute" && !unavailable;
    const reset = resetText(wait.resets_at);
    messages.push(
      isBilling ? (
        <SectionMessage
          key="sandbox"
          appearance="warning"
          actions={[{ text: "See usage", to: "/usage" }]}
        >
          Waiting for a subscription. This organization has no active trial or subscription. An
          owner can subscribe to start new work.
        </SectionMessage>
      ) : isCredit ? (
        <SectionMessage key="sandbox" appearance="warning" actions={open}>
          {unavailable
            ? "The Factorial Managed Key isn't available on this deployment. Use your own Model Provider key on the runtime."
            : `Waiting for model credit: this month's $${wait.limit} model credit on the Factorial Managed Key is used.${monthReset ? ` It starts by itself on ${monthReset}.` : ""} To continue now, use your own Anthropic key on the runtime.`}
        </SectionMessage>
      ) : (
        <SectionMessage
          key="sandbox"
          appearance={unavailable ? "warning" : "information"}
          actions={isCompute ? [{ text: "See usage", to: "/usage" }] : open}
        >
          {unavailable
            ? "The Factorial Managed Key is not available to this organization. Store your own Sandbox Provider key on the runtime."
            : isCompute
              ? `Waiting for compute time. This organization used its ${plural(wait.limit, "hour")} for the week.${reset ? ` Work starts again on ${reset}.` : ""}`
              : wait.scope === "pool"
                ? "Waiting for a sandbox. The Factorial Managed Key is at its limit for all organizations."
                : `Waiting for a sandbox. The Factorial Managed Key runs ${wait.limit} at a time.`}
        </SectionMessage>
      ),
    );
  }
  if (ticketWide && exited && issue.data?.state === "closed") {
    const issueKey = issue.data.key;
    const issueHref = ticketHref(issueKey, tracker);
    const noun = tracker?.ticket_noun ?? "issue";
    messages.push(
      <SectionMessage
        key="closed"
        appearance="information"
        title={`The ${noun} is closed`}
        actions={issueHref ? [{ text: `Open ${noun}`, href: issueHref }] : []}
      >
        {`${capitalized(noun)} ${ticketLabel(issueKey)} is closed on ${tracker?.name ?? host}. Reopen it to re-enter.`}
      </SectionMessage>,
    );
  }
  if (stepWide && condition === "waiting_gate") {
    const gateHref = gatePr ? gatePrHref || (repo ? pullHref(repo, gatePr, forge) : null) : null;
    const noun = pullNoun(forge) === "MR" ? "Merge request" : "Pull request";
    const view = gateHref
      ? [
          {
            text: forge?.kind === "gitlab" ? "View merge request" : "View pull request",
            href: gateHref,
          },
        ]
      : [];
    const redo =
      review?.onRedo && review.redoStep
        ? [{ text: `Redo ${review.redoStep}`, onClick: review.onRedo }]
        : [];
    if (gateClosed) {
      // No Request changes: a rework would continue on the branch of a closed pull request.
      const actions = [
        ...view,
        ...redo,
        ...(onCloseAndExit ? [{ text: "Close and exit", onClick: onCloseAndExit }] : []),
      ];
      messages.push(
        <SectionMessage
          key="gate"
          appearance="warning"
          title={`${noun} closed`}
          actions={actions.length > 0 ? actions : undefined}
        >
          {`${gatePr ? `${noun} #${gatePr}` : `The ${noun.toLowerCase()}`} was closed without merging, so the ticket is held at this gate. Reopen it on ${host} to continue the review, or close the issue and exit the ticket.`}
        </SectionMessage>,
      );
    } else {
      const actions = [
        ...view,
        ...(review?.onOpenPreview ? [{ text: "Open preview", onClick: review.onOpenPreview }] : []),
        ...(review ? [{ text: "Request changes", onClick: review.onRequestChanges }] : []),
        ...redo,
      ];
      messages.push(
        <SectionMessage
          key="gate"
          appearance="information"
          title="Waiting for a review"
          actions={actions.length > 0 ? actions : undefined}
        >
          {gatePr
            ? `${noun} #${gatePr} needs a person's decision before the ticket moves on.`
            : "This step needs a person's decision before the ticket moves on."}
          {gateRun && <GateConflict ticketId={ticket.id} run={gateRun} forge={forge} />}
        </SectionMessage>,
      );
    }
  }
  if (stepWide && awaitingReview) {
    const actions = [
      ...(awaitingReview.openWork ? [awaitingReview.openWork] : []),
      { text: "Open terminal", onClick: awaitingReview.onOpenTerminal },
    ];
    messages.push(
      <SectionMessage
        key="review"
        appearance="warning"
        title="Waiting for your review"
        actions={actions}
      >
        The agent says the work of <Code>{awaitingReview.step}</Code> is ready. Read it, then press
        Approve Output to move the ticket on, or answer the agent to ask for changes.
      </SectionMessage>,
    );
  } else if (stepWide && condition === "waiting_human") {
    messages.push(
      <SectionMessage
        key="waiting"
        appearance="warning"
        title="Waiting for you"
        actions={onOpenTerminal ? [{ text: "Open terminal", onClick: onOpenTerminal }] : undefined}
      >
        The agent waited for an answer and nobody answered, so its session paused. Answer in the
        terminal and press Open session, or remove the <Code>factorial:waiting</Code> label from the
        issue.
      </SectionMessage>,
    );
  }
  if (messages.length === 0) return null;
  return <div className={cx("space-y-2", className)}>{messages}</div>;
}
