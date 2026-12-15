import { useTicketIssue } from "../../api/queries";
import type { TrackerDisplay } from "../../api/types/projects";
import type { TicketDetail } from "../../api/types/tickets";
import { type ForgeHost, forgeName, pullHref, pullNoun, ticketHref } from "../../forge";
import { plural, resetDateText, resetText } from "../../format";
import type { TicketCondition } from "../../status";
import { capitalized, ticketLabel } from "../../ticketKey";
import { cx, SectionMessage } from "../ui";

/**
 * What the ticket's state asks of the reader, each as one message with its way forward: a
 * quarantined ticket and how to requeue it, a ticket whose passes are failing, a ticket waiting
 * for a sandbox, an exited ticket whose issue is closed, and a gate held because its pull request
 * closed, with Close and exit.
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
  redo = null,
  gateClosed = false,
  onCloseAndExit,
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
  /** Redoing the step the held gate reviews, which arms the header's Redo. */
  redo?: { step: string; onRedo: () => void } | null;
  /** The gate's pull request closed without a merge, so the gate holds (decision 79). */
  gateClosed?: boolean;
  /** Arms the header's Close and exit, so there is one confirmation. */
  onCloseAndExit?: () => void;
  /** Layout only. */
  className?: string;
}) {
  const exited = condition === "exited";
  const host = forgeName(forge);
  const issue = useTicketIssue(ticket.id, exited);
  const messages = [];
  if (condition === "quarantined") {
    messages.push(
      <SectionMessage
        key="quarantined"
        appearance="error"
        title="Stopped after repeated errors"
        actions={[{ text: "Requeue ticket", onClick: onRequeue }]}
      >
        Factorial stopped working on this ticket after repeated errors. Find the latest error under
        Orchestrator on the Ticket tab, fix it, then press Requeue ticket.
      </SectionMessage>,
    );
  } else if (failing && condition !== "done") {
    messages.push(
      <SectionMessage key="failing" appearance="warning" title="Couldn't check the ticket">
        Factorial couldn't read this ticket's latest state. It keeps trying, and you don't need to
        do anything yet.
      </SectionMessage>,
    );
  }
  const wait = ticket.sandbox_wait;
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
  if (exited && issue.data?.state === "closed") {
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
  if (gateClosed && condition === "waiting_gate") {
    const gateHref = gatePr ? gatePrHref || (repo ? pullHref(repo, gatePr, forge) : null) : null;
    const noun = pullNoun(forge) === "MR" ? "Merge request" : "Pull request";
    // No Request changes: a rework would continue on the branch of a closed pull request.
    const actions = [
      ...(gateHref
        ? [
            {
              text: forge?.kind === "gitlab" ? "View merge request" : "View pull request",
              href: gateHref,
            },
          ]
        : []),
      ...(redo ? [{ text: `Redo ${redo.step}`, onClick: redo.onRedo }] : []),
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
  }
  if (messages.length === 0) return null;
  return <div className={cx("space-y-2", className)}>{messages}</div>;
}
