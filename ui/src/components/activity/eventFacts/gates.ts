import { shortSha } from "../../../format";
import { str } from "../details";
import {
  COMPLETION_REFUSALS,
  CONFLICT_FIX_REFUSALS,
  changesRefused,
  computeRefused,
  creditWords,
  NO_PLAN,
  RETRY_REFUSALS,
  snippet,
} from "../words";
import { fact, type Handler, ignoredWhy, neededBody, roleOf, strings } from "./shared";

const gateWaiting: Handler = (_d, { label, say, current }) => {
  return {
    label,
    // Never the PR number: the row's own link already names it, on every gate row alike.
    primary: current ? say("Review the pull request, then approve it or request changes") : null,
    long: null,
    tone: "attention",
    significant: true,
  };
};

const gateApproved: Handler = (d, { label }) => {
  const by = str(d.decided_by);
  const basis = str(d.qualified_as);
  const decided =
    basis === "merged" || basis === "forced"
      ? by && `${basis} by ${by}`
      : by && `by ${by}${roleOf(d)}`;
  return {
    label,
    primary: [decided, d.merged_sha ? "merged" : null].filter(Boolean).join(" · ") || null,
    long: null,
    // A forced gate moved on without a review, so it does not read as an approval.
    tone: basis === "forced" ? "attention" : "success",
    significant: true,
  };
};

// The approval stood and GitHub declined the merge, in its own words. Attention, not error:
// the gate still waits, and the merge is tried again on every poll.
const gateMergeRefused: Handler = (d, { label }) => {
  const reason = str(d.reason);
  const by = str(d.approved_by);
  return fact(
    label,
    reason ? snippet(reason) : by && `approved by ${by}`,
    "attention",
    true,
    reason ? { title: "Merge refused", body: reason } : null,
  );
};

// A review the gate weighed and set aside. Attention, not error: the gate still waits.
const gateReviewIgnored: Handler = (d, { label }) => {
  const who = str(d.reviewer);
  const what = str(d.verdict) === "changes_requested" ? "changes requested" : "approval";
  const why = ignoredWhy(d);
  return fact(label, who && `${what} by ${who}${why ? ` (${why})` : ""}`, "attention", true);
};

// Attention, not error: the gate holds, and nothing was sent back (decision 79).
const gatePrClosed: Handler = (_d, { label }) => {
  return fact(label, "closed without merging; the gate holds", "attention", true);
};

// Attention: the merge decided nothing, so the gate waits for an approval.
const gateMergerUnknown: Handler = (_d, { label }) => {
  return fact(label, "merged, but the merger was not reported; the gate waits", "attention", true);
};

const gateRejected: Handler = (d, { label }) => {
  const reason = str(d.reason);
  return fact(label, reason && `${reason}${roleOf(d)}`, "error", true);
};

// Filed under the gate's block: the request is against the review, and the rejection that
// answers it lands beside it. The feedback is folded, like a review comment.
const retryRequested: Handler = (d, { label }) => {
  const by = str(d.requested_by);
  return fact(label, by && `by ${by}`, "attention", true);
};

const stepChangesRequested: Handler = (d, { label }) => {
  const feedback = str(d.feedback);
  const by = str(d.requested_by);
  return fact(
    label,
    by && `by ${by}`,
    "attention",
    true,
    feedback ? { title: "Requested changes", body: feedback } : null,
  );
};

const completionRequested: Handler = (d, { entry, label }) => {
  const by = str(d.requested_by);
  return fact(
    label,
    by && `by ${by}`,
    entry.type === "completion_requested" ? "attention" : "success",
    true,
  );
};

const completionRefused: Handler = (d, { label }) => {
  const reason = str(d.reason) ?? "";
  const failed = strings(d.failures);
  return fact(
    label,
    COMPLETION_REFUSALS[reason] ?? (reason || null),
    "attention",
    true,
    failed.length ? { title: "Expected results not met", body: failed.join("\n") } : null,
  );
};

const stepForced: Handler = (d, { label }) => {
  const by = str(d.requested_by);
  const failed = strings(d.failures);
  return fact(
    label,
    by && `by ${by}`,
    "attention",
    true,
    failed.length ? { title: "Expected results not met", body: failed.join("\n") } : null,
  );
};

const stepApproved: Handler = (d, { label }) => {
  const by = str(d.approved_by);
  const head = str(d.head_sha);
  return {
    label,
    primary: [by && `by ${by}`, head && `at ${shortSha(head)}`].filter(Boolean).join(" ") || null,
    long: null,
    tone: "success",
    significant: true,
  };
};

const stepRetryRequested: Handler = (d, { label }) => {
  const by = str(d.requested_by);
  return fact(label, by && `by ${by}`, "attention", true);
};

const stepRetryRefused: Handler = (d, { label, known }) => {
  const reason = str(d.reason) ?? "";
  const needs = strings(d.needs);
  const unmet = needs.length ? needs : strings(d.unmet);
  const why =
    reason === "sandbox_limit" && d.scope === "compute"
      ? computeRefused(d)
      : reason === "sandbox_limit" && d.scope === "credit"
        ? creditWords(d)
        : reason === "sandbox_limit" && d.scope === "billing"
          ? NO_PLAN
          : (known(RETRY_REFUSALS[reason]) ?? (reason || null));
  const detail = str(d.detail);
  return fact(
    label,
    why && unmet.length ? `${why}: ${unmet.join("; ")}` : why,
    "attention",
    true,
    detail ? { title: "Why the attempt did not start", body: detail } : null,
  );
};

const nextStepWaiting: Handler = (d, { label }) => {
  const needs = strings(d.needs);
  const unmet = strings(d.unmet);
  return {
    label,
    primary: needs[0] ?? unmet[0] ?? null,
    long:
      needs.length || unmet.length
        ? { title: "Waiting for", body: neededBody(needs, unmet) }
        : null,
    tone: "attention",
    significant: true,
  };
};

const stepChangesRefused: Handler = (d, { label, forge }) => {
  const reason = str(d.reason);
  return fact(
    label,
    reason && changesRefused(reason, str(d.step), str(d.reviewed_step), forge),
    "attention",
    true,
  );
};

const gateMergeability: Handler = (d, { label, say }) => {
  const state = str(d.state);
  const base = str(d.base_ref) ?? "its target";
  return {
    label:
      state === "conflicting"
        ? `${say("Pull request conflicts with")} ${base}`
        : state === "behind"
          ? `${say("Pull request is behind")} ${base}`
          : state === "clean"
            ? say("Pull request can merge again")
            : label,
    primary: null,
    long: null,
    tone: state === "clean" ? "success" : "attention",
    significant: true,
  };
};

const conflictFixRequested: Handler = (d, { label }) => {
  const by = str(d.requested_by);
  return fact(label, by && `by ${by}`, "attention", true);
};

const conflictFixRefused: Handler = (d, { label, known }) => {
  const reason = str(d.reason);
  return fact(label, reason && (known(CONFLICT_FIX_REFUSALS[reason]) ?? reason), "attention", true);
};

const gateConflictSentBack: Handler = (d, { label }) => {
  const target = str(d.target_step);
  const by = str(d.requested_by);
  return {
    label,
    primary:
      [target && `to ${target}`, d.request_id == null ? "started by the gate" : by && `by ${by}`]
        .filter(Boolean)
        .join(", ") || null,
    long: null,
    tone: "attention",
    significant: true,
  };
};

export const GATES_FACTS: Record<string, Handler> = {
  gate_waiting: gateWaiting,
  gate_approved: gateApproved,
  gate_merge_refused: gateMergeRefused,
  gate_review_ignored: gateReviewIgnored,
  gate_pr_closed: gatePrClosed,
  gate_merger_unknown: gateMergerUnknown,
  gate_rejected: gateRejected,
  retry_requested: retryRequested,
  step_changes_requested: stepChangesRequested,
  completion_requested: completionRequested,
  step_accepted_on_request: completionRequested,
  completion_refused: completionRefused,
  step_forced: stepForced,
  step_approved: stepApproved,
  step_retry_requested: stepRetryRequested,
  step_retry_refused: stepRetryRefused,
  next_step_waiting: nextStepWaiting,
  step_changes_refused: stepChangesRefused,
  gate_mergeability: gateMergeability,
  conflict_fix_requested: conflictFixRequested,
  conflict_fix_refused: conflictFixRefused,
  gate_conflict_sent_back: gateConflictSentBack,
};
