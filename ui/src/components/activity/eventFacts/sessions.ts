import { formatElapsed } from "../../../format";
import { str } from "../details";
import { FRESH_SESSION_REASONS, resumeRefused, steering, viewClosed } from "../words";
import { fact, type Handler, surfaceOf } from "./shared";

// The three halves of a human interrupt (decision 26). All amber and all significant: these
// are the rows that say why a parked ticket is parked, and the header pill, the graph node and
// the attempt tag above them already read amber for the same reason.
const interruptRequested: Handler = (d, { label }) => {
  return fact(label, surfaceOf(d.requested_via), "attention", true);
};

const interruptOvertaken: Handler = (d, { label }) => {
  return {
    label,
    // The reason, not the outcome: "not applied" alone would leave the reader looking for a
    // fault. Nothing to act on, so no `run_id` here either.
    primary: d.reason === "parked" ? "the run was already paused" : "the run had already finished",
    long: null,
    tone: "attention",
    significant: true,
  };
};

const agentInterrupted: Handler = (_d, { label, current }) => {
  return {
    label,
    // What to do about it, and only while it is still true of the ticket — the rule
    // `gate_waiting` follows. Read as history this is a record that a run was stopped, and an
    // instruction on a settled attempt is an instruction to do something twice.
    // Deliberately not `run_id`: it names nothing a reader can act on.
    primary: current ? "To resume, remove the factorial:interrupted label from the issue" : null,
    long: null,
    tone: "attention",
    significant: true,
  };
};

const agentParked: Handler = (d, { label, current }) => {
  // An idle park waits on a person and is released like an interrupt, under its own label. A
  // rollover resumes on the same tick and asks nothing of anyone, unless that resume was
  // refused and it still holds the run. The terminal's Resume releases either, as the park's
  // comment says.
  if (d.reason === "idle") {
    return {
      label,
      primary: current
        ? "To resume, press Open session or remove the factorial:waiting label from the issue"
        : null,
      long: null,
      tone: "attention",
      significant: true,
    };
  }
  if (d.reason === "exited") {
    return {
      label,
      primary: current
        ? "Ended from its terminal. To resume, press Open session or remove the factorial:interrupted label from the issue"
        : "Ended from its terminal",
      long: null,
      tone: current ? "attention" : "neutral",
      significant: true,
    };
  }
  if (d.reason === "ceiling") {
    // Read as history too: the session stopped on the deployment's limit, not on anyone's say.
    // Only Resume releases it: any token in the repository can remove a label.
    const ran =
      typeof d.live_seconds === "number"
        ? `Paused at the session time limit (${formatElapsed(d.live_seconds)})`
        : "Paused at the session time limit";
    return fact(
      label,
      current ? `${ran}. Press Open session to continue` : ran,
      current ? "attention" : "neutral",
      true,
    );
  }
  return current
    ? {
        label,
        primary:
          "To resume, press Open session or remove the factorial:interrupted label from the issue",
        long: null,
        tone: "attention",
        significant: true,
      }
    : { label, primary: null, long: null, tone: "neutral", significant: false };
};

const agentResumed: Handler = (d, { label }) => {
  const steered = steering(d.comment_count, d.steered_by);
  // An operator's Resume may carry an answer and no comment: "no new instructions" would be
  // wrong about it, and the answer itself stays off the page.
  const comments = typeof d.comment_count === "number" ? d.comment_count : 0;
  const via = surfaceOf(d.via);
  return fact(
    label,
    via ? (comments > 0 ? `${via}, ${steered}` : via) : steered,
    "attention",
    true,
  );
};

// The answer stays on the event for the loop to read, and off the page: it is free text an
// operator typed, and the resumed turn is where it belongs.
const sessionResumeRequested: Handler = (d, { label }) => {
  const by = str(d.by);
  const answered = d.has_answer === true ? ", with an answer" : "";
  return fact(label, by && `by ${by}${answered}`, "attention", true);
};

const sessionResumeRefused: Handler = (d, { label }) => {
  const reason = str(d.reason);
  return fact(label, reason && resumeRefused(reason, d), "attention", true);
};

const sessionResumeSkipped: Handler = (d, { label }) => {
  const reason = str(d.reason);
  return fact(label, reason && (FRESH_SESSION_REASONS[reason] ?? reason), "neutral", false);
};

// The gateway's audit (decision 57): who watched or typed and how much, never what. None of
// it is why anyone opened the page.
const terminalAttached: Handler = (d, { label }) => {
  const by = str(d.by);
  const doing = d.writable === true ? "typing" : "watching";
  const where = d.target === "inspect" ? " in an open session" : "";
  return fact(label, by && `${by}, ${doing}${where}`, "neutral", false);
};

const terminalDetached: Handler = (d, { label }) => {
  const by = str(d.by);
  const seconds = typeof d.seconds === "number" ? d.seconds : null;
  return fact(
    label,
    by && (seconds === null ? by : `${by} after ${formatElapsed(seconds)}`),
    "neutral",
    false,
  );
};

const terminalInput: Handler = (d, { label }) => {
  const by = str(d.by);
  const bytes = typeof d.bytes === "number" ? d.bytes : null;
  return {
    label,
    primary:
      bytes === null ? by : `${bytes} ${bytes === 1 ? "byte" : "bytes"}${by ? ` by ${by}` : ""}`,
    long: null,
    tone: "neutral",
    significant: false,
  };
};

const terminalSeatTaken: Handler = (d, { label }) => {
  const by = str(d.by);
  const from = str(d.from);
  return fact(
    label,
    by && (from ? `${by} took over typing from ${from}` : `${by} started typing`),
    "neutral",
    false,
  );
};

const inspectRequested: Handler = (d, { label }) => {
  const by = str(d.requested_by);
  return { label, primary: by && `by ${by}`, long: null, tone: "neutral", significant: false };
};

const inspectParked: Handler = (d, { label }) => {
  const reason = str(d.reason);
  return fact(
    d.failed === true ? "Session failed" : label,
    reason && viewClosed(reason, d),
    d.failed === true ? "attention" : "neutral",
    false,
  );
};

export const SESSIONS_FACTS: Record<string, Handler> = {
  interrupt_requested: interruptRequested,
  interrupt_overtaken: interruptOvertaken,
  agent_interrupted: agentInterrupted,
  agent_parked: agentParked,
  agent_resumed: agentResumed,
  session_resume_requested: sessionResumeRequested,
  session_resume_refused: sessionResumeRefused,
  session_resume_skipped: sessionResumeSkipped,
  terminal_attached: terminalAttached,
  terminal_detached: terminalDetached,
  terminal_input: terminalInput,
  terminal_seat_taken: terminalSeatTaken,
  inspect_requested: inspectRequested,
  inspect_started: inspectRequested,
  inspect_close_requested: inspectRequested,
  inspect_parked: inspectParked,
};
