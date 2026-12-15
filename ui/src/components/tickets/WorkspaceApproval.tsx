/**
 * The Approval view: what a step waits for a person to decide, and the ways to decide it.
 *
 * An agent step whose postconditions call `request_approval()` offers Approve Output, which binds
 * the run and the branch head it read (`ReviewApproval`). A pull request gate is never approved
 * here (design.md §7.8, §7.20): its main action is the link to approve on the forge, and its
 * change request goes against the agent run it reviews, whose route finds the waiting gate itself.
 */

import { useTicketGatePullRequest } from "../../api/queries";
import type {
  GatePullRequest,
  StepRun,
  TicketDetail,
  TimelineEntry,
} from "../../api/types/tickets";
import { type ForgeHost, forgeName, pullNoun } from "../../forge";
import { latestRunAt } from "../../status";
import { gatePullNumber } from "../activity/links";
import { ChangeRequestForm } from "../activity/PreviewPane";
import { gateReview } from "../activity/preview";
import { ReviewApproval } from "../activity/ReviewApproval";
import { stepAwaitsReview, useReviewOffer } from "../activity/review";
import type { ProcessConfigLike } from "../flow";
import { Icon, LinkButton } from "../ui";
import { GateConflict } from "./GateConflict";
import { isClosedUnmerged } from "./gatePull";
import { decidedBy } from "./WorkspaceAudit";

export const CI_LINE: Record<NonNullable<GatePullRequest["ci"]>, string> = {
  passing: "CI passing",
  failing: "CI failing",
  pending: "CI running",
  none: "No CI ran on the head",
};

export function WorkspaceApproval({
  ticket,
  step,
  run,
  config,
  runs,
  entries,
  forge,
  startOpen = false,
  onSent = () => {},
}: {
  ticket: TicketDetail;
  step: string;
  run: StepRun;
  config: ProcessConfigLike | null;
  /** The ticket's runs of its current generation. */
  runs: StepRun[];
  /** The ticket's log, for the pull request the gate recorded when the forge names none. */
  entries: readonly TimelineEntry[];
  forge: ForgeHost;
  /** The reader came from a "Request changes" on the ticket's message. */
  startOpen?: boolean;
  onSent?: (run: StepRun) => void;
}) {
  const gate = run.kind === "human_gate";
  const waiting = gate && run.status === "waiting";
  const query = useTicketGatePullRequest(ticket.id, waiting);
  // A disabled query still holds the current gate's answer: an earlier gate must not show it.
  const pull = waiting ? query.data : undefined;
  const current = latestRunAt(runs, step)?.id === run.id;
  const offer = useReviewOffer(run, !gate && stepAwaitsReview(config, step), { current });
  const review = gateReview(config, ticket, runs);

  const number = waiting ? gatePullNumber(pull?.number, entries, step) : null;
  const closedUnmerged = isClosedUnmerged(pull);
  // The gate's change request goes against the run it reviews, never the gate's own run.
  const reviewed = waiting && !closedUnmerged && review?.gate === step ? review.run : null;
  const head = pull?.head_ref ?? null;
  const base = pull?.base_ref ?? run.base_ref ?? null;
  const decided = decidedBy(run);
  const reviews = [
    ...(pull?.approved_by ?? []).map((who) => `approved by ${who}`),
    ...(pull?.changes_requested_by ?? []).map((who) => `changes requested by ${who}`),
  ];

  const heading = gate
    ? closedUnmerged
      ? `${pullNoun(forge)} #${number ?? pull?.number} was closed without merging`
      : waiting
        ? `${step} waits for your Approve`
        : `${step} no longer waits for an Approve`
    : offer.state === "hidden"
      ? `${step} does not wait for an Approve now`
      : run.status === "running"
        ? `${step} will wait for your Approve once the agent stops`
        : `${step} waits for your Approve`;

  return (
    <div className="min-h-0 flex-1 overflow-y-auto p-5">
      <section
        aria-label="Approval"
        className="mx-auto flex max-w-[760px] flex-col gap-3 rounded-md border border-l-4 border-default border-l-discovery px-4 py-3"
      >
        <h3 className="text-body font-semibold">{heading}</h3>
        <div className="flex flex-col gap-0.5 text-body-sm text-subtle">
          {number !== null && (
            <p className="flex flex-wrap items-center gap-1">
              {pullNoun(forge)} #{number}
              {head && <span>· {head}</span>}
              {head && base && (
                <>
                  <Icon glyph="arrow-right" size="small" />
                  <span className="sr-only"> into </span>
                  <span>{base}</span>
                </>
              )}
            </p>
          )}
          {pull?.ci && <p>{CI_LINE[pull.ci]}</p>}
          {reviews.length > 0 && <p>Latest reviews: {reviews.join(", ")}</p>}
          {decided && (
            <p>
              {decided.term}: {decided.who}
            </p>
          )}
          {closedUnmerged && (
            <p>
              The ticket is held at this gate. Reopen it on {forgeName(forge)} to continue the
              review, or close the issue and exit the ticket from the message above.
            </p>
          )}
          {waiting && number === null && !query.isPending && (
            <p>
              The gate waits for a {pullNoun(forge)} that {forgeName(forge)} does not list now.
            </p>
          )}
        </div>
        {gate && waiting && <GateConflict ticketId={ticket.id} run={run} forge={forge} />}
        {gate
          ? ((pull?.url && !closedUnmerged) || reviewed) && (
              <div className="flex flex-wrap items-start gap-3">
                {pull?.url && !closedUnmerged && (
                  <LinkButton appearance="primary" href={pull.url}>
                    {`Approve on ${forgeName(forge)}`}
                  </LinkButton>
                )}
                {reviewed && (
                  <div className="min-w-0 flex-1">
                    <ChangeRequestForm
                      ticketId={ticket.id}
                      run={reviewed}
                      gate={step}
                      pr={number}
                      forge={forge}
                      startOpen={startOpen}
                      secondary
                      onSent={onSent}
                    />
                  </div>
                )}
              </div>
            )
          : offer.state !== "hidden" && (
              <ReviewApproval run={run} ticketId={ticket.id} current={current} />
            )}
      </section>
    </div>
  );
}
