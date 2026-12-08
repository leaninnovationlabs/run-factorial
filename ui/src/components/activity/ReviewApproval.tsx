import { useId } from "react";
import { useApproveStep } from "../../api/queries";
import type { Review } from "../../api/types/requests";
import type { StepRun } from "../../api/types/tickets";
import { shortSha } from "../../format";
import { Button, Code, ErrorMessage, ServerText, useActionFeedback } from "../ui";
import { type ReviewButtonState, useReviewOffer } from "./review";

/**
 * Approve a run of a step that awaits review, at the commit its branch ends on now: one line of
 * state and the button. A single press with nothing to confirm: the API refuses a press on a
 * commit the branch has moved past, and a person who approves too early answers the agent next.
 * Mount it where `useReviewOffer`'s `state` is not `hidden`: it is greyed until the review is ready.
 */
export function ReviewApproval({
  run,
  ticketId,
  current = true,
}: {
  run: StepRun;
  ticketId: number;
  current?: boolean;
}) {
  const { review, error, state } = useReviewOffer(run, true, { current });
  const approve = useApproveStep(ticketId);
  useActionFeedback(approve, { errorTitle: "Couldn't approve the step" });
  if (state === "hidden") return null;
  if (!review && error) return <ErrorMessage error={error} title="Couldn't read what to approve" />;
  return (
    <ReviewApprovalView
      review={review}
      state={state}
      isPending={approve.isPending}
      onApprove={(headSha) => approve.mutate({ stepRunId: run.id, headSha })}
    />
  );
}

export function ReviewApprovalView({
  review,
  state = "ready",
  isPending,
  onApprove,
}: {
  review: Review | undefined;
  state?: ReviewButtonState;
  isPending: boolean;
  onApprove: (headSha: string) => void;
}) {
  const lineId = useId();
  if (state === "hidden") return null;
  if (!review?.awaits_review || !review.offered) {
    return (
      <div className="flex flex-wrap items-center justify-between gap-3">
        <p id={lineId} role="status" className="text-body-sm text-subtle">
          {state === "loading" ? "Checking what to approve." : "The agent is still working."}
        </p>
        <Button
          appearance="primary"
          isLoading={state === "loading"}
          aria-disabled
          aria-describedby={lineId}
        >
          Approve Output
        </Button>
      </div>
    );
  }
  const { approval, head_sha: head, branch } = review;
  const disabled = state !== "ready" || review.refusal !== null;
  const current = approval !== null && approval.head_sha === head;
  const moved = approval !== null && head !== null && !current;
  return (
    <div className="flex flex-wrap items-center justify-between gap-3">
      <p id={lineId} role="status" className="text-body-sm text-subtle">
        {current &&
          `Approved by ${approval.approved_by}. The ticket moves on when its other results are there. `}
        {moved && "The branch changed after the last approval. "}
        {review.refusal ? (
          <ServerText text={review.refusal} />
        ) : current ? (
          "An issue comment made after the approval holds the step until it is approved again or resumed."
        ) : (
          <>
            Press Approve Output to move the ticket on. Commit <Code>{shortSha(head)}</Code>
            {branch && (
              <>
                {" "}
                on <Code>{branch}</Code>
              </>
            )}
            .
          </>
        )}
      </p>
      <Button
        appearance="primary"
        isLoading={isPending || state === "loading"}
        aria-disabled={disabled ? true : undefined}
        aria-describedby={disabled ? lineId : undefined}
        onClick={() => !disabled && head && onApprove(head)}
      >
        Approve Output
      </Button>
    </div>
  );
}
