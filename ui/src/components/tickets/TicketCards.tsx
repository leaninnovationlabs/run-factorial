/**
 * A project's tickets as cards: the facts a table row carries (`TicketTable`), laid out as a
 * project's card is. The head says which ticket, with its status at the right; the figures are
 * under their labels; the foot says whose it is and when it last moved.
 *
 * Drawn from the table's own props, ranked, narrowed and paged the same way, so changing the
 * layout changes nothing but the layout. The grid stands on the page, as the Projects page's
 * does; only the empty state is a panel.
 */

import { Link } from "react-router-dom";
import type { TrackerDisplay } from "../../api/types/projects";
import type { TicketListItem } from "../../api/types/tickets";
import type { ForgeHost } from "../../forge";
import { formatCost, formatTokens, NO_VALUE } from "../../format";
import { ticketLabel } from "../../ticketKey";
import { useRowLink } from "../rowLink";
import {
  Code,
  cx,
  PageBar,
  Panel,
  pageOf,
  RelativeTime,
  Skeleton,
  StatTile,
  StatusLozenge,
  Tag,
} from "../ui";
import { IssueActions } from "./IssueActions";
import {
  NO_TICKETS,
  NoTicketsMatch,
  TICKETS_PER_PAGE,
  type TicketViewProps,
  ticketCondition,
  useTicketRows,
} from "./TicketTable";

/** As many across as the panel has room for, never narrower than a title's two lines need. */
const GRID = "grid grid-cols-[repeat(auto-fill,minmax(20rem,1fr))] gap-4";

export function TicketCards({
  tickets,
  tracker,
  forge,
  isLoading,
  isFiltered = false,
  onClearFilter,
  splitsRunning = false,
  only,
  sort = null,
  order = "desc",
  page = 1,
  onSetPage,
}: TicketViewProps) {
  const rows = useTicketRows(tickets, only, sort, order);

  if (rows === undefined && isLoading)
    return (
      <ul aria-label="Tickets" aria-busy="true" className={GRID}>
        {["first", "second", "third"].map((key) => (
          <li key={key}>
            <Skeleton height="13rem" className="rounded-lg" />
          </li>
        ))}
      </ul>
    );
  if (!rows?.length)
    return (
      <Panel>{isFiltered ? <NoTicketsMatch onClearFilter={onClearFilter} /> : NO_TICKETS}</Panel>
    );

  return (
    <div className="space-y-4">
      <ul
        aria-label="Tickets"
        aria-busy={isLoading || undefined}
        className={cx(GRID, isLoading && "opacity-loading")}
      >
        {pageOf(rows, TICKETS_PER_PAGE, page).map((ticket) => (
          <TicketCard
            key={ticket.id}
            ticket={ticket}
            tracker={tracker}
            forge={forge}
            splitsRunning={splitsRunning}
          />
        ))}
      </ul>
      <PageBar
        label="Tickets"
        total={rows.length}
        rowsPerPage={TICKETS_PER_PAGE}
        page={page}
        onSetPage={onSetPage}
      />
    </div>
  );
}

function TicketCard({
  ticket,
  tracker,
  forge,
  splitsRunning,
}: {
  ticket: TicketListItem;
  tracker: TrackerDisplay | null;
  forge: ForgeHost;
  splitsRunning: boolean;
}) {
  const href = `/tickets/${ticket.id}`;
  const link = useRowLink(href);
  const used = ticket.input_tokens + ticket.output_tokens > 0;
  return (
    // biome-ignore lint/a11y/useKeyWithClickEvents: the number's own link is the keyboard's way in; this repeats it for a mouse
    <li
      onClick={link.onClick}
      className={cx(
        "flex min-w-0 flex-col rounded-lg border border-default bg-surface transition-colors hover:bg-surface-hovered",
        link.className,
      )}
    >
      <div className="flex flex-1 flex-col gap-1 px-4 pt-3 pb-4">
        <div className="flex items-start justify-between gap-3">
          <span className="inline-flex min-w-0 items-center gap-1">
            <Link to={href} className="text-heading-xs hover:underline">
              {ticketLabel(ticket.external_key)}
            </Link>
            <IssueActions
              ticketId={ticket.id}
              externalKey={ticket.external_key}
              tracker={tracker}
              forge={forge}
            />
          </span>
          <StatusLozenge status={ticketCondition(ticket, splitsRunning)} />
        </div>
        {ticket.title && (
          <h3 className="line-clamp-2 pt-0.5 text-heading-sm text-default">{ticket.title}</h3>
        )}
        <div className="flex flex-wrap items-center gap-2 pt-1">
          <Tag>{ticket.process_key}</Tag>
          <Code>{ticket.current_step}</Code>
        </div>
      </div>
      <div className="grid grid-cols-2 gap-x-4 border-t border-default px-4 py-3">
        <StatTile
          spacing="compact"
          label="Cost"
          value={
            Number(ticket.cost_usd) > 0 ? formatCost(ticket.cost_usd, ticket.cost_estimated) : null
          }
          // The line is held when there are no tokens to put on it, so the cards of a row keep
          // their figures level.
          caption={used ? formatTokens(ticket.input_tokens, ticket.output_tokens) : " "}
        />
        <StatTile spacing="compact" label="Runs" value={String(ticket.attempts)} />
      </div>
      <div className="flex items-baseline justify-between gap-3 border-t border-default px-4 py-3 text-body-sm">
        <span className="min-w-0 truncate text-subtle">
          Owner<span className="text-default"> · {ticket.owner_at_admission || NO_VALUE}</span>
        </span>
        <span className="shrink-0 text-subtlest">
          Updated <RelativeTime iso={ticket.updated_at} />
        </span>
      </div>
    </li>
  );
}
