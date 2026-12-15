import { useState } from "react";
import { useTerminalRequests } from "../../api/queries";
import type { StepRun } from "../../api/types/tickets";
import { ROLE_DOT } from "../../status";
import { Button, PulseDot, RelativeTime, showFlag, TextArea, useActionFeedback } from "../ui";

/**
 * The right panel's card for a parked attempt: the agent's question with an answer box, or, for a
 * park with no question (an idle park, an interrupt), "The agent is parked" with an optional one.
 * It sends the terminal's own resume request; the page shows the run resumed from the next poll,
 * never on its own.
 */
export function WorkspaceAsk({
  run,
  ticketId,
  question,
  parked,
  at,
}: {
  run: StepRun;
  ticketId: number;
  /** Agent-written text, shown as text. */
  question: string | null;
  parked: "question" | "idle" | "interrupted";
  /** When the park began. */
  at?: string | null;
}) {
  const [answer, setAnswer] = useState("");
  const { resume } = useTerminalRequests(run.id, ticketId);
  useActionFeedback(resume, { errorTitle: "Couldn't resume the session" });
  const asking = parked === "question" && question !== null;
  return (
    <section
      aria-label={asking ? "The agent asks" : "The agent is parked"}
      className="mx-3 mt-3 mb-2 rounded-lg border border-warning bg-surface p-3"
    >
      <div className="flex items-center gap-2">
        <PulseDot tone={ROLE_DOT.warning} live />
        <h3 className="min-w-0 flex-1 text-body font-semibold">
          {asking ? "The agent asks" : "The agent is parked"}
        </h3>
        {at && (
          <span className="shrink-0 text-body-sm text-subtlest">
            <RelativeTime iso={at} />
          </span>
        )}
      </div>
      {asking && (
        <p className="mt-2 whitespace-pre-wrap break-words text-body text-default">{question}</p>
      )}
      <form
        className="mt-3 space-y-2"
        onSubmit={(event) => {
          event.preventDefault();
          resume.mutate(answer.trim() ? answer : null, {
            onSuccess: (result) => {
              if (result.status === "pending") {
                showFlag({ appearance: "info", title: "A resume was already requested" });
              }
            },
          });
        }}
      >
        <TextArea
          id="workspace-answer"
          label={asking ? "Your answer" : "Your answer (optional)"}
          placeholder="Goes to the session's prompt"
          value={answer}
          onChange={(event) => setAnswer(event.target.value)}
          minimumRows={3}
        />
        <Button type="submit" appearance="primary" spacing="compact" isLoading={resume.isPending}>
          {asking ? "Send and resume" : "Resume"}
        </Button>
      </form>
    </section>
  );
}
