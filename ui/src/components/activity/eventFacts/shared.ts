import type { TimelineEntry } from "../../../api/types/tickets";
import type { ForgeHost } from "../../../forge";
import type { ConditionTone } from "../../../status";
import { issueNumber, str } from "../details";
import type { EventLink } from "../links";
import { SURFACES } from "../words";

export interface LongContent {
  title: string;
  body: string;
  /** The same link the row shows, carried into the modal so it is clickable there too. */
  link?: EventLink;
}

export interface EventFacts {
  /** Human label. `agent_completed` reads as "Agent completed", not as an enum member. */
  label: string;
  /** The single fact worth a row. Null means the label alone says everything. */
  primary: string | null;
  /**
   * When the attempt an event booked comes due, for the event types that book a future attempt.
   * The row counts down to it rather than printing it, so it is an ISO string here and not a
   * formatted one — the value changes every second and `factsFor` is computed once per poll.
   */
  dueAt?: string;
  /** Folded under its row behind a Disclosure. */
  long: LongContent | null;
  tone: ConditionTone;
  /**
   * Whether this event is why someone opened the page. `step_started` / `step_completed` bracket
   * the real events without being one; a failure or a gate decision is one. Drives emphasis, so
   * that scanning lands on the events that mean something.
   */
  significant: boolean;
  /** The row of a type this dashboard does not know, whose fact is a raw field and its value. */
  raw?: boolean;
}

export type Say = (text: string) => string;

/** What a handler reads besides the event's details; `current` is the block the ticket is
 *  stopped at (`heldAt`). */
export interface FactsContext {
  entry: TimelineEntry;
  label: string;
  say: Say;
  known: (text: string | undefined) => string | undefined;
  current: boolean;
  forge?: ForgeHost;
}

export type Handler = (d: Record<string, unknown>, ctx: FactsContext) => EventFacts;

export function fact(
  label: string,
  primary: string | null,
  tone: ConditionTone,
  significant: boolean,
  long: LongContent | null = null,
): EventFacts {
  return { label, primary, long, tone, significant };
}

/** A request's surface in the worker's words; null on a row without one, or with a label's. */
export function surfaceOf(via: unknown): string | null {
  return SURFACES[str(via) ?? ""] ?? null;
}

/** " (admin)" when the reviewer counted by their repository role rather than by name. */
export function roleOf(d: Record<string, unknown>): string {
  const role = str(d.permission);
  return str(d.qualified_as) === "permission" && role ? ` (${role})` : "";
}

/** Why a gate set a review aside, in the reviewer's terms. */
export function ignoredWhy(d: Record<string, unknown>): string | null {
  switch (str(d.reason)) {
    case "app":
      return "the App's own review";
    case "bot":
      return "a bot not named in approvers";
    case "not_named":
      return "not named in approvers";
    case "merge_gate":
      return "this gate waits for the merge";
    case "below_permission": {
      const held = str(d.permission);
      return `${held && held !== "none" ? held : "no"} access, needs ${str(d.required) ?? "more"}`;
    }
    default:
      return str(d.reason);
  }
}

/** A delivery to a tracker's own webhook records the tracker's kind (`api/routes/webhooks.py`);
 *  GitHub's and GitLab's deliveries do not, and a kind this build has no name for says so
 *  neutrally. */
export function trackerUpdate(d: Record<string, unknown>): string | null {
  const kind = str(d.tracker);
  if (!kind) return null;
  return /^[A-Za-z][\w-]{0,31}$/.test(kind)
    ? `${kind.charAt(0).toUpperCase()}${kind.slice(1)} update`
    : "Tracker update";
}

export const WEBHOOK_SUBJECTS: Record<string, string> = {
  issues: "Issue",
  issue_comment: "Comment",
  pull_request: "Pull request",
  pull_request_review: "Review",
  pull_request_review_comment: "Review comment",
  push: "Push",
  check_suite: "Check suite",
};

/** "Pull request closed, merged · #42 · by operator", from what the receiver kept of the
 *  delivery (`api/routes/webhooks.py::_facts`). A row from before it kept any of that shows
 *  the bare event name. */
export function webhookSummary(d: Record<string, unknown>): string | null {
  const event = str(d.github_event);
  if (!event) return null;
  const words = (value: unknown) => str(value)?.replaceAll("_", " ");
  const subject = WEBHOOK_SUBJECTS[event] ?? event;
  const action = words(d.action);
  const on =
    event === "issue_comment" ? ` on ${d.on_pull_request === true ? "pull request" : "issue"}` : "";
  const outcome = [
    d.merged === true ? "merged" : null,
    words(d.review_state),
    words(d.conclusion),
    str(d.label),
  ].filter((part): part is string => Boolean(part));
  const head = [subject, action].filter(Boolean).join(" ") + on;
  const number = typeof d.number === "number" ? `#${d.number}` : null;
  const sender = str(d.sender);
  return [
    outcome.length > 0 ? `${head}, ${outcome.join(", ")}` : head,
    number ?? str(d.branch),
    sender && `by ${sender}`,
  ]
    .filter(Boolean)
    .join(" · ");
}

/** GitLab's `X-Gitlab-Event` where dropping its " Hook" does not already say it. */
export const GITLAB_SUBJECTS: Record<string, string> = {
  "Note Hook": "Comment",
  "Merge Request Hook": "Merge request",
};

/** GitLab names an action in the imperative, and one person's approval apart from the merge
 *  request becoming approved. */
export const GITLAB_ACTIONS: Record<string, string> = {
  open: "opened",
  close: "closed",
  reopen: "reopened",
  update: "updated",
  merge: "merged",
  create: "created",
  approval: "approval added",
  unapproval: "approval removed",
};

/** `webhookSummary` for a GitLab delivery (`api/routes/webhooks.py::_gitlab_facts`): "Merge
 *  request merged · !5 · by jane". A pipeline has no action, so its status stands as one. */
export function gitlabSummary(d: Record<string, unknown>): string | null {
  const event = str(d.gitlab_event);
  if (!event) return null;
  const words = (value: unknown) => str(value)?.replaceAll("_", " ");
  const raw = str(d.action);
  const action = raw ? (GITLAB_ACTIONS[raw] ?? words(raw)) : words(d.conclusion);
  const onRequest = d.on_pull_request === true;
  const number = typeof d.number === "number" ? d.number : null;
  const on =
    event === "Note Hook" && number !== null ? ` on ${onRequest ? "merge request" : "issue"}` : "";
  const head =
    [GITLAB_SUBJECTS[event] ?? event.replace(/ Hook$/, ""), action].filter(Boolean).join(" ") + on;
  const added = listOf(d.labels_added, str);
  const removed = listOf(d.labels_removed, str);
  const labels = [added && `labeled ${added}`, removed && `unlabeled ${removed}`].filter(
    (part): part is string => Boolean(part),
  );
  const sender = str(d.sender);
  return [
    [head, ...labels].join(", "),
    number !== null
      ? `${onRequest || event === "Merge Request Hook" ? "!" : "#"}${number}`
      : str(d.branch),
    sender && `by ${sender}`,
  ]
    .filter(Boolean)
    .join(" · ");
}

/** The cancelled, closed-pull-request and deleted-branch lines a restart and a redo share. */
export function removedLines(d: Record<string, unknown>, say: Say) {
  const cancelled = runAt(d.cancelled);
  const closed = listOf(d.closed_prs, prNumber);
  const deleted = listOf(d.deleted_branches, str);
  return {
    cancelled: cancelled && `Canceled ${cancelled}`,
    closed: closed && `${say("Closed pull requests")} ${closed}`,
    deleted: deleted && `Deleted branches ${deleted}`,
  };
}

export function prNumber(value: unknown): string | null {
  const number = issueNumber(value);
  return number && `#${number}`;
}

/** What a restart took down (`ticket_restarted`), a line each, or null when it took nothing. */
export function restartRemoved(d: Record<string, unknown>, say: Say): string | null {
  const { cancelled, closed, deleted } = removedLines(d, say);
  const abandoned = runAt(d.abandoned);
  return (
    [cancelled, abandoned && `Closed the paused session of ${abandoned}`, closed, deleted]
      .filter(Boolean)
      .join("\n") || null
  );
}

/** What a redo did (`step_redone`), a line each, or null when it did nothing beyond the move. */
export function redoRemoved(d: Record<string, unknown>, say: Say): string | null {
  const { cancelled, closed, deleted } = removedLines(d, say);
  const parked = runAt(d.ended_parked);
  const kept = listOf(d.kept_branches, str);
  const merged = listOf(d.merged_prs_left, prNumber);
  return (
    [
      cancelled,
      parked && `Ended the paused session of ${parked}`,
      closed,
      deleted,
      kept && `Kept branches ${kept}, which an earlier step uses`,
      merged &&
        `${say("Left pull requests")} ${merged} merged, because a merge can't be undone and a later check can still see it`,
    ]
      .filter(Boolean)
      .join("\n") || null
  );
}

/** `{step, attempt}` as "impl attempt 2", or null for anything else. */
export function runAt(value: unknown): string | null {
  if (typeof value !== "object" || value === null) return null;
  const { step, attempt } = value as { step?: unknown; attempt?: unknown };
  const name = str(step);
  return name && typeof attempt === "number" ? `${name} attempt ${attempt}` : null;
}

/** What a step still needs, one per line, then the rules that said so. Rows from before `needs`
 *  existed carry the rules alone. */
export function neededBody(needs: string[], rules: string[]): string {
  if (!needs.length) return rules.join("\n");
  if (!rules.length) return needs.join("\n");
  return `${needs.join("\n")}\n\nRules checked:\n${rules.join("\n")}`;
}

/** The string items of a list detail, none for anything else. */
export function strings(value: unknown): string[] {
  return Array.isArray(value) ? value.filter((f): f is string => typeof f === "string") : [];
}

/** A list's readable items, comma-joined, or null when it has none. */
export function listOf(value: unknown, item: (entry: unknown) => string | null): string | null {
  const items = Array.isArray(value)
    ? value.map(item).filter((entry): entry is string => entry !== null)
    : [];
  return items.length > 0 ? items.join(", ") : null;
}

export function hostOf(url: string): string {
  try {
    return new URL(url).host;
  } catch {
    return url;
  }
}
