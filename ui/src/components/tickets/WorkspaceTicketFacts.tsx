import type { ReactNode } from "react";
import { useTicketIssue } from "../../api/ticketQueries";
import type { TrackerDisplay } from "../../api/types/projects";
import type { GatePullRequest, StepRun, TicketDetail } from "../../api/types/tickets";
import { type ForgeHost, inForgeTerms, pullNoun } from "../../forge";
import { formatRelative, NO_VALUE, shortSha } from "../../format";
import { capitalized, ticketLabel } from "../../ticketKey";
import { Lozenge, TagGroup } from "../ui";
import { isClosedUnmerged } from "./gatePull";
import { CI_LINE } from "./WorkspaceApproval";
import { LabelChip } from "./WorkspaceTicket";
import { SCENE_LOZENGE, type Scene } from "./workspaceScene";

/** The Ticket tab's side panel: where the ticket stands and what it is tied to. */
export function WorkspaceTicketFacts({
  ticket,
  scene,
  standing,
  pull,
  gatePull,
  process,
  forge,
  tracker,
  gateSteps,
}: {
  ticket: TicketDetail;
  scene: Scene;
  /** The attempt the ticket stands at. */
  standing: StepRun | null;
  /** The ticket's latest pull request number, as the log or the gate read names it. */
  pull: string | null;
  /** The waiting gate's live pull request read, when there is one. */
  gatePull: GatePullRequest | undefined;
  process: { process_key: string; source_commit_sha: string } | undefined;
  forge: ForgeHost;
  tracker: TrackerDisplay | null;
  gateSteps: ReadonlySet<string>;
}) {
  const issue = useTicketIssue(ticket.id, true).data;
  const lozenge = SCENE_LOZENGE[scene];
  const step = standing ? `${standing.step_name} #${standing.attempt}` : null;
  const statusLine =
    scene === "waiting" && step
      ? `${step} waits for your answer`
      : scene === "gate" && isClosedUnmerged(gatePull)
        ? `${pullNoun(forge)} #${pull ?? gatePull?.number} was closed without merging`
        : scene === "gate"
          ? `Waiting for a person's Approve${pull ? ` on ${pullNoun(forge)} #${pull}` : ""}`
          : scene === "running" && step
            ? `${step} is running`
            : null;
  const pullLine = gatePull
    ? [
        gatePull.merged ? "Merged" : gatePull.state === "closed" ? "Closed" : "Open",
        gatePull.ci ? CI_LINE[gatePull.ci] : null,
        gatePull.head_ref && gatePull.base_ref
          ? `${gatePull.head_ref} into ${gatePull.base_ref}`
          : gatePull.head_ref,
      ]
        .filter(Boolean)
        .join(" · ")
    : null;
  return (
    <dl className="divide-y divide-default">
      <FactRow term="Status" sub={statusLine}>
        <span className="inline-flex flex-wrap items-center gap-2">
          <Lozenge appearance={lozenge.role}>{lozenge.label}</Lozenge>
          {scene !== "done" && scene !== "queued" && `at ${ticket.current_step}`}
        </span>
      </FactRow>
      <FactRow term="Assignee">{issue?.assignees?.join(", ") || NO_VALUE}</FactRow>
      <FactRow
        term="Labels"
        sub="The orchestrator writes factorial:* labels. A person's edit is input."
      >
        {issue?.labels && issue.labels.length > 0 ? (
          <TagGroup>
            {issue.labels.map((label) => (
              <LabelChip key={label} label={label} gateSteps={gateSteps} />
            ))}
          </TagGroup>
        ) : (
          NO_VALUE
        )}
      </FactRow>
      <FactRow term={inForgeTerms("Pull request", forge)} sub={pullLine}>
        {pull ? `#${pull}` : NO_VALUE}
      </FactRow>
      <FactRow term="Process" sub="pinned at admission">
        {process ? (
          <span className="font-mono">
            {process.process_key} · {shortSha(process.source_commit_sha)}
          </span>
        ) : (
          NO_VALUE
        )}
      </FactRow>
      <FactRow
        term={capitalized(tracker?.ticket_noun ?? "issue")}
        sub={
          issue?.created_at
            ? [
                `Opened ${formatRelative(issue.created_at)}${issue.author ? ` by ${issue.author}` : ""}`,
                issue.updated_at && `updated ${formatRelative(issue.updated_at)}`,
              ]
                .filter(Boolean)
                .join(" · ")
            : null
        }
      >
        <span className="font-mono">{ticketLabel(ticket.external_key)}</span>
      </FactRow>
    </dl>
  );
}

function FactRow({
  term,
  sub = null,
  children,
}: {
  term: string;
  sub?: string | null;
  children: ReactNode;
}) {
  return (
    <div className="space-y-1 px-3 py-2">
      <dt className="text-body-sm font-semibold text-subtle">{term}</dt>
      <dd className="text-body text-default">{children}</dd>
      {sub && <dd className="text-body-sm text-subtle">{sub}</dd>}
    </div>
  );
}
