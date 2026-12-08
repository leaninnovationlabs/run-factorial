import { shortSha } from "../../../format";
import { dueFrom, str } from "../details";
import { OUTPUT_LABELS, PAGE_LABELS, previewStop, snippet } from "../words";
import { fact, type Handler, hostOf, neededBody, strings } from "./shared";

const agentSpawned: Handler = (d, { label }) => {
  const agent = str(d.agent);
  // The slug, never `runtime`: that is the adapter kind, which names no runtime a reader can
  // open.
  const runtime = str(d.runtime_slug);
  const on = agent && runtime ? `${agent} on ${runtime}` : (agent ?? runtime);
  // A rework and a Retry both continue an earlier attempt's session.
  const from = d.resumed_from as { attempt?: unknown } | undefined;
  const continued = typeof from?.attempt === "number" ? `continued attempt ${from.attempt}` : null;
  return fact(label, on && continued ? `${on}, ${continued}` : (on ?? continued), "neutral", false);
};

const agentCompleted: Handler = (d, { label }) => {
  const summary = str(d.summary);
  return {
    label,
    primary: summary && snippet(summary),
    long: summary ? { title: "Agent summary", body: summary } : null,
    // A run a person forced past its failed conditions ended, but it did not succeed.
    tone: str(d.forced_by) ? "attention" : "success",
    significant: true,
  };
};

// `failure_summary` is the plain sentence; rows from before it existed fall back to the raw
// reason, which stays the detail either way.
const agentFailed: Handler = (d, { label }) => {
  const reason = str(d.failure_reason);
  const summary = str(d.failure_summary) ?? reason;
  return fact(
    label,
    summary && snippet(summary),
    "error",
    true,
    reason ? { title: "Failure details", body: reason } : null,
  );
};

const postconditionFailed: Handler = (d, { label }) => {
  const needs = strings(d.needs);
  const failed = strings(d.failures);
  return {
    label,
    primary: needs[0] ?? failed[0] ?? null,
    long:
      needs.length || failed.length
        ? { title: "Expected results missing", body: neededBody(needs, failed) }
        : null,
    tone: "error",
    significant: true,
  };
};

const retryScheduled: Handler = (d, { label }) => {
  return {
    label,
    primary: null,
    // `due_at`, which the worker emits (`worker/failures.py`) — not `backoff`, which it
    // never has. The row printed nothing at all for as long as it read the wrong key.
    dueAt: dueFrom(d.due_at),
    long: null,
    tone: "attention",
    significant: true,
  };
};

const actionExecuted: Handler = (d, { label }) => {
  return fact(label, str(d.action) ?? str(d.contract_sha), "success", true);
};

// Not significant: a URL arriving says nothing about whether the step worked, and the
// Preview button on the block header is the way to it.
const previewUrlUpdated: Handler = (d, { label }) => {
  const urls: unknown[] = Array.isArray(d.urls) ? d.urls : [];
  const first = urls.find(
    (entry): entry is { url: string } =>
      typeof entry === "object" &&
      entry !== null &&
      typeof (entry as { url?: unknown }).url === "string",
  );
  // A URL recorded before a run could have several services.
  const url = first?.url ?? str(d.url);
  return fact(url ? label : "Preview withdrawn", url && hostOf(url), "neutral", false);
};

const previewRequested: Handler = (d, { label }) => {
  const by = str(d.requested_by);
  return fact(label, by && `by ${by}`, "neutral", false);
};

const previewStarted: Handler = (d, { label }) => {
  const reason = str(d.reason);
  const stop = reason === null ? null : previewStop(reason);
  return fact(
    label,
    stop?.said ?? null,
    "neutral",
    false,
    stop?.more ? { title: "Why the preview stopped", body: stop.more } : null,
  );
};

// The reason can quote the sandbox's own output; it is folded, and shown as text.
const previewFailed: Handler = (d, { label }) => {
  const reason = str(d.reason);
  return fact(
    label,
    reason?.split("\n")[0] ?? null,
    "attention",
    false,
    reason ? { title: "Why the preview failed", body: reason } : null,
  );
};

// Not significant, like the page: the Files button is the way to them. Without this case
// the default would print the files array.
const runOutputsObserved: Handler = (d, { label }) => {
  const status = str(d.status);
  const files = Array.isArray(d.files) ? d.files.length : 0;
  return {
    label: status === "observed" ? label : (OUTPUT_LABELS[status ?? ""] ?? label),
    primary:
      status === "observed"
        ? `${files} ${files === 1 ? "file" : "files"}`
        : status === "lookup_failed"
          ? str(d.reason)
          : status === "no_branch"
            ? str(d.branch)
            : null,
    long: null,
    tone: status === "ambiguous" || status === "lookup_failed" ? "attention" : "neutral",
    significant: false,
  };
};

// Recorded only while `preview.page` existed; the log keeps those, so the activity still
// words them. Not significant, like a URL arriving.
const previewPageObserved: Handler = (d, { label }) => {
  const status = str(d.status);
  const commit = str(d.commit);
  return {
    label: PAGE_LABELS[status ?? ""] ?? label,
    primary:
      status === "published"
        ? commit
          ? shortSha(commit)
          : null
        : status === "lookup_failed"
          ? str(d.reason)
          : null,
    long: null,
    tone: status === "ambiguous" || status === "lookup_failed" ? "attention" : "neutral",
    significant: false,
  };
};

const stepEntered: Handler = (d, { label }) => {
  const from = str(d.from_step);
  const reason = str(d.reason);
  return {
    label,
    // Where the ticket came FROM, because `reject_rerun`, `restart` and `redo` run the graph
    // backward and the entered step's name alone reads as an ordinary advance.
    primary:
      reason === "restart"
        ? `restart${from ? `, from ${from}` : ""}`
        : reason === "redo"
          ? `redone${from ? `, from ${from}` : ""}`
          : reason === "conflict_fix"
            ? `conflict fix${from ? `, sent back from ${from}` : ""}`
            : reason === "conflict_fixed"
              ? `conflict fixed${from ? `, from ${from}` : ""}`
              : from &&
                (reason === "reject_rerun" ? `rework, sent back from ${from}` : `from ${from}`),
    long: null,
    tone: "neutral",
    // Bracketing, like the two below: it says the ticket moved, never why anyone should care.
    significant: false,
  };
};

const stepStarted: Handler = (_d, { label }) => {
  return fact(label, null, "neutral", false);
};

export const RUNS_FACTS: Record<string, Handler> = {
  agent_spawned: agentSpawned,
  agent_completed: agentCompleted,
  shadow_accepted: agentCompleted,
  agent_failed: agentFailed,
  action_failed: agentFailed,
  check_failed: agentFailed,
  postcondition_failed: postconditionFailed,
  retry_scheduled: retryScheduled,
  action_executed: actionExecuted,
  preview_url_updated: previewUrlUpdated,
  preview_requested: previewRequested,
  preview_stop_requested: previewRequested,
  preview_kept: previewRequested,
  preview_started: previewStarted,
  preview_stopped: previewStarted,
  preview_failed: previewFailed,
  run_outputs_observed: runOutputsObserved,
  run_outputs_progress: runOutputsObserved,
  preview_page_observed: previewPageObserved,
  step_entered: stepEntered,
  step_started: stepStarted,
  step_completed: stepStarted,
};
