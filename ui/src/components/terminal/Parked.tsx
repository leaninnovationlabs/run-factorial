import type { ReactNode } from "react";
import type { StepRun, TerminalInfo, TerminalParked } from "../../api/types/tickets";
import { asSentence } from "../activity/words";
import { Code, SectionMessage } from "../ui";
import { CloseCode } from "./protocol";
import { OpenSession, ResumeForm } from "./SessionControls";

/** What the agent asked: its own text, shown as text. */
export function Question({ text }: { text: string }) {
  return (
    <>
      The agent asked:
      <blockquote className="my-1 border-l-2 border-default pl-3 text-default">{text}</blockquote>
    </>
  );
}

const PARKED_TITLE: Record<string, string> = {
  idle: "Waiting for you",
  user: "Interrupted",
  exited: "Ended from the terminal",
  rollover: "Session paused",
  ceiling: "Session time limit reached",
};

/** What the session's work still lacks: in words, or as the rules a park from before words
 *  recorded. */
function stillMissing(parked: TerminalParked): string | null {
  if (parked.needs?.length) return `Still missing: ${parked.needs.join(", ")}.`;
  if (parked.unmet?.length) return `Still missing: ${parked.unmet.join("; ")}.`;
  return null;
}

function parkedLead(
  parked: TerminalParked,
  offered: boolean,
  whyNot: string | null,
  ready: boolean,
): ReactNode {
  const missing = stillMissing(parked);
  return (
    <>
      {parked.turn_error && !parked.question && (
        <>
          The agent's last reply failed:
          <blockquote className="my-1 whitespace-pre-wrap border-l-2 border-default pl-3 text-default">
            {parked.turn_error}
          </blockquote>
        </>
      )}
      {parkedReason(parked, offered, whyNot, ready)}
      {missing && ` ${missing}`}
    </>
  );
}

function parkedReason(
  parked: TerminalParked,
  offered: boolean,
  whyNot: string | null,
  ready: boolean,
): ReactNode {
  const asked = parked.question ? <Question text={parked.question} /> : null;
  if (!offered) {
    // Neither Open session nor the label would continue it: say why instead of offering either.
    return (
      <>
        {asked}
        {whyNot
          ? asSentence(whyNot)
          : "This is an earlier attempt. Only the ticket's current attempt can be resumed."}
      </>
    );
  }
  if (ready) {
    return (
      <>
        {asked}
        The agent's work is ready for your review. Press Approve Output, or answer here and press
        Open session to ask for changes.
      </>
    );
  }
  switch (parked.reason) {
    case "idle":
      return (
        <>
          {asked ? (
            <>
              {asked}
              Nobody answered, so the session paused.
            </>
          ) : (
            "The agent waited at its prompt and nobody answered, so the session paused."
          )}{" "}
          Answer here and press Open session, or remove the <Code>factorial:waiting</Code> label
          from the issue.
        </>
      );
    case "user":
      return (
        <>
          Someone stopped this session. Press Open session to continue it, or remove the{" "}
          <Code>factorial:interrupted</Code> label from the issue.
        </>
      );
    case "exited":
      return (
        <>
          Someone ended this session from its terminal before it was accepted. Press Open session to
          continue it, or remove the <Code>factorial:interrupted</Code> label from the issue.
        </>
      );
    case "ceiling":
      return (
        <>
          {asked}
          The session reached its time limit and paused. Press Open session to continue. Removing
          the <Code>factorial:interrupted</Code> label won't resume it.
        </>
      );
    default:
      return (
        <>
          The session paused and couldn't continue on its own. Press Open session to continue, or
          remove the <Code>factorial:interrupted</Code> label from the issue.
        </>
      );
  }
}

/** A parked session: what paused it, Approve when the step awaits review, and the one button. */
export function Parked({
  run,
  ticketId,
  info,
  parked,
  resumes,
  canTerminal,
  ready,
  approve,
  onAsked,
  onRefused,
}: {
  run: StepRun;
  ticketId: number;
  info: TerminalInfo;
  parked: TerminalParked;
  resumes: boolean;
  canTerminal: boolean;
  /** The step awaits review and its branch has a commit to approve. */
  ready: boolean;
  approve: ReactNode;
  onAsked: () => void;
  onRefused: () => void;
}) {
  const readyAtIdle = ready && parked.reason === "idle";
  return (
    <>
      <SectionMessage
        appearance="warning"
        title={
          readyAtIdle
            ? "Waiting for your review"
            : (PARKED_TITLE[parked.reason] ?? "Session paused")
        }
      >
        {parkedLead(
          parked,
          resumes,
          info.why_not_code === CloseCode.PARKED ? null : info.why_not,
          readyAtIdle,
        )}
      </SectionMessage>
      {approve}
      {resumes ? (
        <ResumeForm
          run={run}
          ticketId={ticketId}
          info={info}
          ready={ready}
          onAsked={onAsked}
          onRefused={onRefused}
        />
      ) : (
        info.enabled &&
        canTerminal && <OpenSession run={run} ticketId={ticketId} info={info} onAsked={onAsked} />
      )}
    </>
  );
}
