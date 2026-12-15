/** The slim bar's one line: where the attempt, the ticket or the issue in the selected tab stands. */

import type { StepRun, TicketDetail } from "../../api/types/tickets";
import { formatElapsed, NO_VALUE } from "../../format";
import { runShown } from "../../status";
import { ticketLabel } from "../../ticketKey";
import type { ParkFacts, Scene } from "./workspaceScene";

/** "3m ago", in the bar's short form. */
function ago(iso: string | null | undefined, now: number): string {
  if (!iso) return NO_VALUE;
  const seconds = Math.max(0, Math.round((now - new Date(iso).getTime()) / 1000));
  if (seconds < 60) return "just now";
  const minutes = Math.floor(seconds / 60);
  if (minutes < 60) return `${minutes}m ago`;
  const hours = Math.floor(minutes / 60);
  if (hours < 24) return `${hours}h ${minutes % 60}m ago`;
  return `${Math.floor(hours / 24)}d ${hours % 24}h ago`;
}

/** Why a failed run failed, in a few words, or null where the run does not say. The acceptance
 *  writes the unmet rules as the reason, each a predicate call. */
function failureClass(run: StepRun): string | null {
  if (run.status === "timeout") return "timed out";
  if (run.status === "cancelled") return "canceled";
  const unmet =
    run.checks?.some((check) => check.holds === false) ||
    /postcondition|^[a-z_]+\(/i.test(run.failure_reason ?? "");
  return unmet ? "expected results missing" : null;
}

const parts = (...words: (string | null)[]) => words.filter(Boolean).join(" · ");

/**
 * A run's line. `scene` is the ticket's, for the attempt the ticket stands at, and null for any
 * other attempt, which reads by its own status. `exitedAt` is when the ticket exited.
 */
export function slimStatus(
  run: StepRun,
  scene: Scene | null,
  now: number,
  park: ParkFacts | null,
  exitedAt: string | null = null,
  /** The waiting gate's pull request, named ("PR #262"), when it was closed without a merge. */
  closedPull: string | null = null,
): string {
  const ended = run.ended_at ?? run.started_at ?? run.created_at;
  if (scene === "exited")
    return `Ticket exited at ${run.step_name} · ${ago(exitedAt ?? ended, now)}`;
  const shown = runShown(run);
  const by = (who: string | null) => (who ? ` by ${who}` : "");

  if (run.kind === "human_gate") {
    const when = ago(ended, now);
    switch (shown) {
      case "waiting":
        if (closedPull)
          return `${closedPull} was closed without merging · ${ago(run.started_at ?? run.created_at, now)}`;
        return `Waiting for an Approve · ${ago(run.started_at ?? run.created_at, now)}`;
      case "approved":
        return `Approved${by(run.decided_by)} · ${when}`;
      case "rejected":
        return `Changes requested${by(run.decided_by)} · ${when}`;
      case "conflict_sent_back":
        return `Sent back for a conflict fix · ${when}`;
      case "forced":
        return `Forced complete${by(run.forced_by)} · ${when}`;
      case "set_aside":
        return `Approval set aside · ${when}`;
      default:
        return `Approval canceled · ${when}`;
    }
  }

  const attempt = `Attempt ${run.attempt}`;
  if (shown === "set_aside") return `${attempt} set aside · ${ago(run.superseded_at, now)}`;
  if (shown === "forced")
    return `${attempt} forced complete${by(run.forced_by)} · ${ago(ended, now)}`;
  if (park?.reason === "parked") {
    return park.question
      ? `${attempt} waiting for your answer · asked ${ago(park.at, now)}`
      : `${attempt} parked at its prompt · ${ago(park.at, now)}`;
  }
  if (park?.reason === "paused") {
    return `${attempt} paused at the session time limit · ${ago(park.at, now)}`;
  }
  if (park?.reason === "interrupted" || run.status === "interrupted") {
    return `${attempt} interrupted${by(park?.by ?? null)} · ${ago(park?.at ?? ended, now)}`;
  }
  if (scene === "blocked") {
    return parts(`${attempt} blocked`, failureClass(run), ago(ended, now));
  }
  switch (run.status) {
    case "running":
    case "idle":
    case "waiting":
      return run.started_at
        ? `${attempt} running · ${formatElapsed((now - new Date(run.started_at).getTime()) / 1000)}`
        : `${attempt} running`;
    case "succeeded":
    case "approved":
      return `${attempt} succeeded · ${ago(ended, now)}`;
    case "timeout":
    case "cancelled":
      return `${attempt} ${failureClass(run)} · ${ago(ended, now)}`;
    default:
      return parts(`${attempt} failed`, failureClass(run), ago(ended, now));
  }
}

/** The Ticket tab's line: the issue, its state and where the ticket is; a ticket with no run yet
 *  says when it was admitted. `state` is the issue's own, `open` or `closed`, once it is read. */
export function ticketSlimStatus(
  ticket: Pick<TicketDetail, "external_key" | "current_step" | "admitted_at">,
  scene: Scene,
  now: number,
  issue: { noun: string; repo: string | null; state: string | null },
): string {
  if (scene === "queued") return `Waiting to start · admitted ${ago(ticket.admitted_at, now)}`;
  const label = ticketLabel(ticket.external_key);
  // A key that is a number reads with its repository, as the forge writes it: `widgets#38`.
  const name =
    label.startsWith("#") && issue.repo ? `${issue.repo.split("/").at(-1)}${label}` : label;
  const where =
    scene === "done"
      ? "done"
      : scene === "exited"
        ? `exited at ${ticket.current_step}`
        : `at ${ticket.current_step}`;
  return parts(`${issue.noun} ${name}`, issue.state, where);
}
