import { type ReactNode, useMemo, useState } from "react";
import { type IssueActivityPage, useIssueActivity, useTicketIssue } from "../../api/ticketQueries";
import type { TrackerDisplay } from "../../api/types/projects";
import type { IssueActivityItem, TicketDetail, TimelineEntry } from "../../api/types/tickets";
import { type ForgeHost, forgeName, inForgeTerms, ticketHref } from "../../forge";
import { formatRelative } from "../../format";
import { BOARD_LANE_TOKEN, type TicketCondition } from "../../status";
import { ticketLabel } from "../../ticketKey";
import { factsFor } from "../activity/facts";
import { AssistantText } from "../assistant/items/AssistantText";
import {
  Button,
  cx,
  ErrorMessage,
  type Glyph,
  Icon,
  LinkButton,
  Lozenge,
  SegmentedControl,
  Spinner,
  Tag,
} from "../ui";
import { SCENE_LOZENGE, type Scene } from "./workspaceScene";

/** The ticket-level events of Factorial's own log the Orchestrator filter lists. */
const ORCHESTRATOR_TYPES = new Set([
  "ticket_admitted",
  "ticket_exited",
  "ticket_reentered",
  "ticket_restarted",
  "ticket_requeued",
  "unblocked",
]);

type Filter = "all" | "comments" | "events" | "orchestrator";

type FeedItem =
  | { from: "issue"; at: string; key: string; item: IssueActivityItem }
  | { from: "log"; at: string; key: string; entry: TimelineEntry };

/** The Ticket tab: the issue as its tracker shows it now, read live each time and stored nowhere
 *  but its title (design.md §2.9), with the orchestrator's own ticket-level events beside it. */
export function WorkspaceTicket({
  ticket,
  scene,
  tracker,
  forge,
  entries,
  gateSteps,
}: {
  ticket: TicketDetail;
  scene: Scene;
  tracker: TrackerDisplay | null;
  forge: ForgeHost;
  entries: readonly TimelineEntry[];
  /** The pinned process's gate steps, whose `factorial:<step>` label takes the gate's colour. */
  gateSteps: ReadonlySet<string>;
}) {
  const issue = useTicketIssue(ticket.id, true);
  const activity = useIssueActivity(ticket.id, true);
  const [filter, setFilter] = useState<Filter>("all");
  const host = tracker?.name ?? forgeName(forge);
  const noun = tracker?.ticket_noun ?? "issue";
  const href = ticketHref(ticket.external_key, tracker);

  const unsupported =
    activity.data?.pages.some((page: IssueActivityPage) => "unsupported" in page) ?? false;
  const feed = useMemo(() => {
    const pages = activity.data?.pages ?? [];
    // Pages come newest first, each oldest first inside.
    const read: FeedItem[] = [...pages].reverse().flatMap((page) =>
      "items" in page
        ? page.items.map((item) => ({
            from: "issue" as const,
            at: item.at,
            key: `i${item.id}`,
            item,
          }))
        : [],
    );
    const logged: FeedItem[] = entries
      .filter((entry) => ORCHESTRATOR_TYPES.has(entry.type))
      .map((entry) => ({ from: "log", at: entry.created_at, key: `e${entry.id}`, entry }));
    return [...read, ...logged].sort((a, b) => Date.parse(a.at) - Date.parse(b.at));
  }, [activity.data, entries]);
  const kindOf = (row: FeedItem): Filter =>
    row.from === "log" ? "orchestrator" : row.item.kind === "comment" ? "comments" : "events";
  const count = (kind: Filter) => feed.filter((row) => kindOf(row) === kind).length;
  const shown = filter === "all" ? feed : feed.filter((row) => kindOf(row) === filter);
  const lozenge = SCENE_LOZENGE[scene];

  if (!issue.data) {
    return issue.error ? (
      <div className="p-6">
        <ErrorMessage
          error={issue.error}
          title={`Couldn't read the ${noun}`}
          onRetry={() => issue.refetch()}
        />
      </div>
    ) : (
      <Spinner label={`Reading the ${noun}`} />
    );
  }
  const data = issue.data;
  return (
    <div className="min-h-0 flex-1 overflow-y-auto">
      <article className="mx-auto max-w-3xl space-y-4 px-6 pt-5 pb-10">
        <header className="space-y-2">
          <h2 className="text-heading-md">
            <span className="font-normal text-subtlest">{ticketLabel(data.key)}</span> {data.title}
          </h2>
          <div className="flex flex-wrap items-center gap-2 text-body-sm text-subtle">
            <Lozenge
              appearance={data.state === "closed" ? "discovery" : "success"}
              isBold
              iconBefore={data.state === "closed" ? "status-success" : "status-information"}
            >
              {data.state === "closed" ? "Closed" : "Open"}
            </Lozenge>
            <span>
              {data.author && <strong className="font-semibold text-default">{data.author}</strong>}{" "}
              opened this {noun} {formatRelative(data.created_at)}
              {data.comment_count != null &&
                ` · ${data.comment_count} ${data.comment_count === 1 ? "comment" : "comments"}`}
            </span>
            <Lozenge appearance={lozenge.role}>{lozenge.label}</Lozenge>
          </div>
        </header>

        <Card who={data.author} bot={false} line={`opened ${formatRelative(data.created_at)}`}>
          {data.body.trim() ? (
            <AssistantText text={data.body} plainLinks />
          ) : (
            <p className="text-body text-subtle">No description.</p>
          )}
        </Card>

        <section
          aria-label="Activity"
          data-assist-anchor="ticket.activity"
          className="space-y-3 border-t border-default pt-4"
        >
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h3 className="text-body">
              <span className="font-semibold">Activity</span>{" "}
              <span className="text-body-sm text-subtle">oldest first</span>
            </h3>
            <SegmentedControl
              label="Show"
              spacing="compact"
              value={filter}
              onChange={setFilter}
              options={[
                { value: "all" as const, label: "All", count: feed.length },
                ...(unsupported
                  ? []
                  : [
                      { value: "comments" as const, label: "Comments", count: count("comments") },
                      { value: "events" as const, label: "Events", count: count("events") },
                    ]),
                {
                  value: "orchestrator" as const,
                  label: "Orchestrator",
                  count: count("orchestrator"),
                },
              ]}
            />
          </div>
          {unsupported && (
            <p className="text-body-sm text-subtle">
              This ticket source doesn't show its activity here.
            </p>
          )}
          {activity.hasNextPage && (
            <Button
              spacing="compact"
              appearance="ghost"
              isLoading={activity.isFetchingNextPage}
              onClick={() => activity.fetchNextPage()}
            >
              Show older
            </Button>
          )}
          {activity.error && !activity.data ? (
            <ErrorMessage
              error={activity.error}
              title="Couldn't read the activity"
              onRetry={() => activity.refetch()}
            />
          ) : activity.isPending ? (
            <Spinner label="Reading the activity" />
          ) : shown.length === 0 ? (
            <p className="text-body-sm text-subtle">Nothing here yet.</p>
          ) : (
            <ol className="space-y-3">
              {shown.map((row) => (
                <li key={row.key}>
                  {row.from === "log" ? (
                    <LogRow entry={row.entry} forge={forge} />
                  ) : row.item.kind === "comment" ? (
                    <Card
                      who={row.item.actor}
                      bot={row.item.is_bot}
                      line={`commented ${formatRelative(row.item.at)}`}
                    >
                      <AssistantText text={row.item.body ?? ""} plainLinks />
                    </Card>
                  ) : (
                    <EventRow item={row.item} gateSteps={gateSteps} />
                  )}
                </li>
              ))}
            </ol>
          )}
        </section>

        <footer className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-dashed border-default p-3 text-body-sm text-subtle">
          <span>
            {inForgeTerms(
              `Read live from the ${noun} on ${host}. The orchestrator stores only the title; a comment here is observed input, not a command.`,
              forge,
            )}
          </span>
          {href && (
            <LinkButton href={href} spacing="compact" iconBefore="link-external">
              {`Comment on ${host}`}
            </LinkButton>
          )}
        </footer>
      </article>
    </div>
  );
}

function Avatar({ who, bot }: { who: string | null; bot: boolean }) {
  const letters = (who ?? "?")
    .replace(/\[bot\]$/, "")
    .slice(0, 2)
    .toUpperCase();
  return (
    <span
      aria-hidden="true"
      className={cx(
        "flex size-8 shrink-0 items-center justify-center text-body-sm font-semibold",
        bot
          ? "rounded-md bg-neutral-bold text-inverse"
          : "rounded-full bg-information text-information",
      )}
    >
      {letters}
    </span>
  );
}

function Card({
  who,
  bot,
  line,
  children,
}: {
  who: string | null;
  bot: boolean;
  line: string;
  children: ReactNode;
}) {
  return (
    <div className="flex gap-3">
      <Avatar who={who} bot={bot} />
      <div className="min-w-0 flex-1 rounded-md border border-default">
        <div className="flex flex-wrap items-center gap-2 border-b border-default bg-surface-sunken px-3 py-1.5 text-body-sm text-subtle">
          <strong className="font-semibold text-default">{who ?? "Someone"}</strong>
          {bot && <Lozenge>bot</Lozenge>}
          <span>{line}</span>
        </div>
        <div className="px-3 py-2">{children}</div>
      </div>
    </div>
  );
}

/** The board's colour for what a `factorial:*` label says, or null for a label of the team's. */
function labelCondition(label: string, gateSteps: ReadonlySet<string>): TicketCondition | null {
  if (!label.startsWith("factorial:")) return null;
  const name = label.slice("factorial:".length);
  const fixed: Record<string, TicketCondition> = {
    waiting: "waiting_human",
    blocked: "blocked",
    interrupted: "interrupted",
    exit: "exited",
    done: "done",
  };
  return fixed[name] ?? (gateSteps.has(name) ? "waiting_gate" : "running");
}

export function LabelChip({
  label,
  removed = false,
  gateSteps,
}: {
  label: string;
  removed?: boolean;
  gateSteps: ReadonlySet<string>;
}) {
  const condition = removed ? null : labelCondition(label, gateSteps);
  return (
    <Tag
      elemBefore={
        condition && (
          <span
            aria-hidden="true"
            className="size-2 shrink-0 rounded-full"
            style={{ background: BOARD_LANE_TOKEN[condition] }}
          />
        )
      }
    >
      <span className={cx("font-mono", removed && "line-through")}>{label}</span>
    </Tag>
  );
}

const EVENT_GLYPH: Record<NonNullable<IssueActivityItem["event"]>, Glyph> = {
  labeled: "lane",
  unlabeled: "lane",
  assigned: "user",
  unassigned: "user",
  review_requested: "approval",
  closed: "status-success",
  reopened: "refresh",
  renamed: "edit",
};

function eventWords(item: IssueActivityItem): string {
  switch (item.event) {
    case "labeled":
      return "added";
    case "unlabeled":
      return "removed";
    case "assigned":
      return `assigned ${item.detail ?? "someone"}`;
    case "unassigned":
      return `unassigned ${item.detail ?? "someone"}`;
    case "review_requested":
      return `requested a review from ${item.detail ?? "someone"}`;
    case "closed":
      return "closed this";
    case "reopened":
      return "reopened this";
    case "renamed":
      return `changed the title to ${item.detail ?? ""}`;
    default:
      return "changed this";
  }
}

function Row({ glyph, at, children }: { glyph: Glyph; at: string; children: ReactNode }) {
  return (
    <div className="flex items-start gap-3 text-body-sm text-subtle">
      <span
        aria-hidden="true"
        className="ml-1 flex size-6 shrink-0 items-center justify-center rounded-full bg-neutral"
      >
        <Icon glyph={glyph} size="small" />
      </span>
      <span className="flex min-w-0 flex-1 flex-wrap items-center gap-1.5 pt-0.5">{children}</span>
      <span className="shrink-0 pt-0.5">{formatRelative(at)}</span>
    </div>
  );
}

function EventRow({
  item,
  gateSteps,
}: {
  item: IssueActivityItem;
  gateSteps: ReadonlySet<string>;
}) {
  return (
    <Row glyph={item.event ? EVENT_GLYPH[item.event] : "history"} at={item.at}>
      <strong className="font-semibold text-default">{item.actor ?? "Someone"}</strong>
      <span>{eventWords(item)}</span>
      {item.labels.map((label) => (
        <LabelChip
          key={label}
          label={label}
          removed={item.event === "unlabeled"}
          gateSteps={gateSteps}
        />
      ))}
    </Row>
  );
}

function LogRow({ entry, forge }: { entry: TimelineEntry; forge: ForgeHost }) {
  const facts = factsFor(entry, false, forge);
  const by = entry.details.requested_by;
  return (
    <Row glyph="process-status" at={entry.created_at}>
      <strong className="font-semibold text-default">{facts.label}</strong>
      {typeof by === "string" && by && <span>by {by}</span>}
      {facts.primary && <span>· {facts.primary}</span>}
    </Row>
  );
}
