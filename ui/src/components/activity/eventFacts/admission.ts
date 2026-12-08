import { shortSha } from "../../../format";
import { ticketLabel } from "../../../ticketKey";
import { dueFrom, str, ticketKey } from "../details";
import {
  computeWait,
  creditWords,
  EXIT_CAUSES,
  NO_PLAN,
  REDO_REFUSALS,
  REFUSAL_REASONS,
  snippet,
} from "../words";
import { fact, type Handler, redoRemoved, restartRemoved, surfaceOf } from "./shared";

const ticketAdmitted: Handler = (d, { label }) => {
  return fact(label, str(d.owner) && `assigned to ${str(d.owner)}`, "neutral", true);
};

const admissionRefused: Handler = (d, { label }) => {
  // No ticket exists, which IS the finding: an issue somebody meant for the factory never
  // entered it. `detail` carries the fix; the reason names the family.
  const reason = str(d.reason);
  const detail = str(d.detail);
  return fact(
    label,
    reason ? (REFUSAL_REASONS[reason] ?? reason) : null,
    "attention",
    true,
    detail ? { title: "What to change", body: detail } : null,
  );
};

// Opened as the App for an MCP client (design.md §7.16). Project-scoped: a ticket, if one
// follows, starts at `ticket_admitted`. The title and body stay on GitHub.
const issueCreateRequested: Handler = (d, { label }) => {
  const by = str(d.requested_by);
  const via = surfaceOf(d.requested_via);
  return fact(label, by && (via ? `by ${by} ${via}` : `by ${by}`), "neutral", true);
};

const issueCreated: Handler = (d, { label }) => {
  const key = ticketKey(d.external_key) ?? ticketKey(d.number);
  return fact(label, key && ticketLabel(key), "neutral", true);
};

const escalated: Handler = (d, { label }) => {
  const reason = str(d.reason) ?? str(d.failure_reason);
  const summary = str(d.reason) ?? str(d.failure_summary) ?? reason;
  return fact(
    label,
    summary && snippet(summary),
    "error",
    true,
    reason ? { title: "Escalation", body: reason } : null,
  );
};

// The runtime cannot run a session yet: the ticket waits, and the worker asks again by itself.
const spawnRefused: Handler = (d, { label }) => {
  const refusal = str(d.refusal);
  return fact(
    label,
    refusal && snippet(refusal),
    "attention",
    true,
    refusal ? { title: "Why the runtime refused", body: refusal } : null,
  );
};

// A start held by the Factorial Managed Key's limit: written once per entry of the step, and
// again when the scope, the limit, the reset or the held attempt changes.
const sandboxLimitWaiting: Handler = (d, { label }) => {
  const limit = typeof d.limit === "number" ? d.limit : null;
  const isCompute = d.scope === "compute";
  if (d.scope === "credit") {
    return fact("Waiting for model credit", creditWords(d), "attention", true);
  }
  if (d.scope === "billing") {
    return fact("Waiting for a subscription", NO_PLAN, "attention", true);
  }
  return {
    label: isCompute ? "Waiting for compute time" : label,
    primary:
      limit === 0
        ? "not available to this organization"
        : isCompute
          ? computeWait(d)
          : d.scope === "pool"
            ? "the shared pool is full"
            : `limit of ${limit ?? "?"} for this organization`,
    long: null,
    tone: "attention",
    significant: true,
  };
};

// Not step-scoped (the tick died before it knew which step it was on), unlike every other
// failure row above — see `segmentsFrom`, which falls back to filing it under "unknown".
const ticketQuarantined: Handler = (d, { label }) => {
  const error = str(d.error);
  return fact(
    label,
    error && snippet(error),
    "error",
    true,
    error ? { title: "Error details", body: error } : null,
  );
};

// A spawn that could not reach the sandbox service: the ticket waits, the worker asks again on
// every pass, and it is written once per outage. The exception is for whoever runs the service.
const substrateUnavailable: Handler = (d, { label }) => {
  const error = str(d.error);
  return fact(
    label,
    "The sandbox service couldn't be reached. Factorial keeps trying.",
    "attention",
    true,
    error ? { title: "Error details", body: error } : null,
  );
};

// The answer to the row above, and the only operator gesture the API performs rather than
// requests — so it is neutral rather than attention: nothing is pending and nothing is wrong.
const ticketRequeued: Handler = (d, { label }) => {
  const via = surfaceOf(d.requested_via);
  const failures = str(d.failures);
  return fact(
    label,
    via && failures ? `${via}, after ${failures} failed checks` : via,
    "neutral",
    true,
  );
};

// Exit and re-entry (decision 29). Neutral, not amber: an exited ticket asks nothing of
// anyone, which is the point of sending it away. Only a refusal is a request for a person.
const exitRequested: Handler = (d, { label }) => {
  return {
    label,
    primary:
      [surfaceOf(d.requested_via), d.close_issue === true ? "closing the issue" : null]
        .filter(Boolean)
        .join(", ") || null,
    long: null,
    tone: "neutral",
    significant: true,
  };
};

const ticketExited: Handler = (d, { label }) => {
  return fact(label, EXIT_CAUSES[str(d.via) ?? ""] ?? null, "neutral", true);
};

const ticketReentered: Handler = (d, { label }) => {
  return {
    label,
    primary: d.resumed === true ? "continued the interrupted session" : null,
    // The same countdown `unblocked` gets, for the same wait.
    dueAt: dueFrom(d.due_at),
    long: null,
    tone: "neutral",
    significant: true,
  };
};

const reentryRefused: Handler = (d, { label }) => {
  return fact(label, REFUSAL_REASONS[str(d.reason) ?? ""] ?? null, "attention", true);
};

// A restart (#321): the request, the worker's answer, or its refusal. The answer has a block
// of its own on the entry node (`segmentsFrom`), so it reads as the boundary it is.
const restartRequested: Handler = (d, { label }) => {
  const to = str(d.target_sha);
  return {
    label,
    primary:
      [to && `onto ${shortSha(to)}`, surfaceOf(d.requested_via)].filter(Boolean).join(", ") || null,
    long: null,
    tone: "neutral",
    significant: true,
  };
};

const ticketRestarted: Handler = (d, { label, say }) => {
  const lane = str(d.process);
  const to = str(d.to_sha);
  const from = str(d.from_sha);
  const by = str(d.requested_by);
  const via = surfaceOf(d.requested_via);
  const onto = to
    ? [
        lane ? `on ${lane} @ ${shortSha(to)}` : `on ${shortSha(to)}`,
        from && `(was ${shortSha(from)})`,
      ]
        .filter(Boolean)
        .join(" ")
    : null;
  const removed = restartRemoved(d, say);
  return {
    label,
    primary:
      [onto, by && (via ? `by ${by} ${via}` : `by ${by}`)].filter(Boolean).join(" · ") || null,
    long: removed ? { title: "What the restart removed", body: removed } : null,
    tone: "neutral",
    significant: true,
  };
};

const restartRefused: Handler = (d, { label }) => {
  const detail = str(d.detail);
  return fact(
    label,
    REFUSAL_REASONS[str(d.reason) ?? ""] ?? null,
    "attention",
    true,
    detail ? { title: "Why the restart was refused", body: detail } : null,
  );
};

// A redo (decision 76): the request, the worker's answer, or its refusal. The answer has a
// block of its own on the step it starts again (`segmentsFrom`), as a restart's does. The
// note is the person's words to the agent, shown as text and nowhere else.
const redoRequested: Handler = (d, { label }) => {
  const target = str(d.target_step);
  const note = str(d.note);
  return {
    label,
    primary:
      [target && `of ${target}`, surfaceOf(d.requested_via)].filter(Boolean).join(", ") || null,
    long: note ? { title: "Note for the fresh agent", body: note } : null,
    tone: "neutral",
    significant: true,
  };
};

const stepRedone: Handler = (d, { label, say }) => {
  const target = str(d.target_step);
  const by = str(d.requested_by);
  const removed = redoRemoved(d, say);
  return fact(
    label,
    [target && `from ${target}`, by && `by ${by}`].filter(Boolean).join(" ") || null,
    "neutral",
    true,
    removed ? { title: "What the redo did", body: removed } : null,
  );
};

const redoRefused: Handler = (d, { label, known }) => {
  const reason = str(d.reason) ?? "";
  const detail = str(d.detail);
  return fact(
    label,
    known(REDO_REFUSALS[reason]) ?? (reason || null),
    "attention",
    true,
    detail ? { title: "Why the redo was refused", body: detail } : null,
  );
};

const ticketDone: Handler = (_d, { label }) => {
  return fact(label, null, "success", true);
};

// Amber, like the `unblocked` that answers it: a person is releasing an escalation.
const unblockRequested: Handler = (d, { label }) => {
  return fact(label, surfaceOf(d.requested_via), "attention", true);
};

const unblocked: Handler = (d, { label }) => {
  return {
    label,
    primary: null,
    // The same countdown a retry gets, because it is the same wait: the granted attempt is
    // still gated on `_retry_ready`, which reads the failed run's own backoff. Null wherever
    // that wait is not a clock — a gate, or an unmet precondition
    // (`worker/reconcile.py::_grant_attempt`).
    dueAt: dueFrom(d.due_at),
    long: null,
    tone: "attention",
    significant: true,
  };
};

export const ADMISSION_FACTS: Record<string, Handler> = {
  ticket_admitted: ticketAdmitted,
  admission_refused: admissionRefused,
  issue_create_requested: issueCreateRequested,
  issue_created: issueCreated,
  escalated: escalated,
  spawn_refused: spawnRefused,
  sandbox_limit_waiting: sandboxLimitWaiting,
  ticket_quarantined: ticketQuarantined,
  substrate_unavailable: substrateUnavailable,
  ticket_requeued: ticketRequeued,
  exit_requested: exitRequested,
  reentry_requested: exitRequested,
  ticket_exited: ticketExited,
  ticket_reentered: ticketReentered,
  reentry_refused: reentryRefused,
  unblock_refused: reentryRefused,
  restart_requested: restartRequested,
  ticket_restarted: ticketRestarted,
  restart_refused: restartRefused,
  redo_requested: redoRequested,
  step_redone: stepRedone,
  redo_refused: redoRefused,
  ticket_done: ticketDone,
  unblock_requested: unblockRequested,
  unblocked: unblocked,
};
