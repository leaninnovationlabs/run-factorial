import { useEffect, useId, useRef, useState } from "react";
import { useTerminalRequests } from "../../api/queries";
import type { StepRun, TerminalInfo } from "../../api/types/tickets";
import { formatAbsolute } from "../../format";
import { asSentence, viewClosed } from "../activity/words";
import { Button, ConfirmPopup, ErrorMessage, Form, SectionMessage, Spinner, TextArea } from "../ui";

/** The API's own limit on an answer (`ResumeSessionIn`). */
const MAX_ANSWER = 8000;

/** An open session, above its terminal: what it is and how long its workspace stays. */
export function OpenSessionNote({ keptUntil }: { keptUntil: string | null }) {
  return (
    <p className="px-3 text-body-sm text-subtle">
      Read-only view of the agent's session as it ended. It closes when nobody has it open.
      {keptUntil && ` You can reopen it until ${formatAbsolute(keptUntil)}.`}
    </p>
  );
}

/** Close session: ends the open view for everyone, so a view others are watching asks first. */
export function CloseSession({
  run,
  ticketId,
  viewers,
}: {
  run: StepRun;
  ticketId: number;
  viewers: number;
}) {
  const { closeSession } = useTerminalRequests(run.id, ticketId);
  const others = viewers - 1;
  const close = () => closeSession.mutate();
  // The route answers before the loop ends the view; the view going away unmounts this control.
  const closing = closeSession.isSuccess;
  const label = closing ? "Closing…" : "Close session";
  const disabledReason = closing ? "Closing the session…" : undefined;
  return (
    <div className="flex shrink-0 flex-col items-end gap-1">
      {others > 0 ? (
        <ConfirmPopup
          label={label}
          title="Close the session?"
          consequence={`${others} ${others === 1 ? "other is" : "others are"} watching. Closing ends it for everyone.`}
          confirmLabel="Close session"
          resetKey={String(run.id)}
          spacing="compact"
          isPending={closeSession.isPending}
          disabledReason={disabledReason}
          onConfirm={close}
        />
      ) : (
        <Button
          spacing="compact"
          isLoading={closeSession.isPending}
          disabledReason={disabledReason}
          onClick={close}
        >
          {label}
        </Button>
      )}
      <ErrorMessage error={closeSession.error} title="Couldn't close the session" />
    </div>
  );
}

/** Open session on a run that can resume: it resumes the session in its kept workspace, the
 *  answer as its next turn. A REQUEST the loop honours on the pass it wakes, so the button holds
 *  until that pass answers; the answer stays in its box until then, since a refused or
 *  already-waiting resume did not send it. */
export function ResumeForm({
  run,
  ticketId,
  info,
  ready,
  onAsked,
  onRefused,
}: {
  run: StepRun;
  ticketId: number;
  info: TerminalInfo;
  ready: boolean;
  onAsked: () => void;
  /** The resume asked for will bring no connection. */
  onRefused: () => void;
}) {
  const { resume } = useTerminalRequests(run.id, ticketId);
  const [answer, setAnswer] = useState("");
  const [note, setNote] = useState<string | null>(null);
  const noteId = useId();
  const pending = info.resume_pending;
  // A resume that stops waiting while the session is still parked here was refused.
  const wasPending = useRef(pending);
  useEffect(() => {
    if (wasPending.current && !pending) {
      setNote("The session couldn't be resumed. The ticket's activity says why.");
      onRefused();
    }
    wasPending.current = pending;
  }, [pending, onRefused]);
  return (
    <Form
      aria-label="Open the session"
      className="space-y-2"
      onSubmit={() => {
        if (pending || resume.isPending) return;
        const sent = answer.trim() ? answer : null;
        setNote(null);
        resume.mutate(sent, {
          onSuccess: (result) => {
            // `pending`: a resume was already waiting, and the API recorded nothing of this one.
            if (result.status === "pending") {
              setNote(
                sent === null
                  ? "A resume was already requested."
                  : "A resume was already requested. Your answer wasn't sent.",
              );
            } else {
              onAsked();
            }
          },
        });
      }}
    >
      <TextArea
        label="Your answer"
        helperMessage="Optional. Type an answer for the agent, or leave it empty to reconnect."
        maxLength={MAX_ANSWER}
        minimumRows={3}
        value={answer}
        readOnly={pending || resume.isPending}
        onChange={(event) => setAnswer(event.target.value)}
      />
      <ErrorMessage error={resume.error} title="Couldn't resume the session" />
      <div className="flex flex-wrap items-center gap-3">
        <Button
          type="submit"
          // Approve is the step's way on once there is work to approve; this asks for more.
          appearance={ready ? "default" : "primary"}
          isLoading={resume.isPending}
          aria-disabled={pending || undefined}
          aria-describedby={pending || note ? noteId : undefined}
        >
          Open session
        </Button>
        <p id={noteId} role="status" className="text-body-sm text-subtle">
          {note ?? (pending ? "Resuming. The terminal reconnects in a moment." : "")}
        </p>
      </div>
    </Form>
  );
}

/** Open session, read-only: a REQUEST the inspect pass honours, read back every 2 seconds while it
 *  starts. */
export function OpenSession({
  run,
  ticketId,
  info,
  onAsked,
}: {
  run: StepRun;
  ticketId: number;
  info: TerminalInfo;
  onAsked: () => void;
}) {
  const { openSession } = useTerminalRequests(run.id, ticketId);
  const progress = useRef<HTMLDivElement>(null);
  const { status, reason, reason_details: reasonDetails, startable, unavailable } = info.inspect;
  const starting = status === "starting";
  // The button goes as the session starts: keep the focus with what replaced it.
  useEffect(() => {
    if (starting && openSession.isSuccess) progress.current?.focus();
  }, [starting, openSession.isSuccess]);
  if (!startable && !starting && !unavailable && !reason) return null;
  return (
    <div ref={progress} tabIndex={-1} className="space-y-2 rounded-md outline-none">
      {status === "parked" && reason && (
        <p className="text-body-sm text-subtle">
          The last open session closed: {viewClosed(reason, reasonDetails).replace(/\.$/, "")}.
        </p>
      )}
      {status === "failed" && reason && (
        <SectionMessage appearance="warning">
          The session couldn't open: {viewClosed(reason, reasonDetails).replace(/\.$/, "")}.
        </SectionMessage>
      )}
      {starting ? (
        <Spinner inline delay={0} label="Opening the session…" />
      ) : startable ? (
        <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
          <Button
            isLoading={openSession.isPending}
            onClick={() => openSession.mutate(undefined, { onSuccess: onAsked })}
          >
            Open session
          </Button>
          {info.kept_until && (
            <span className="text-body-sm text-subtle">
              You can open it until {formatAbsolute(info.kept_until)}.
            </span>
          )}
        </div>
      ) : (
        unavailable &&
        unavailable !== info.why_not && (
          <p className="text-body-sm text-subtle">{asSentence(unavailable)}</p>
        )
      )}
      <ErrorMessage error={openSession.error} title="Couldn't open the session" />
    </div>
  );
}
