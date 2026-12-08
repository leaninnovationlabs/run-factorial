/**
 * A project's tickets: the table, its status filter, sort and page, all kept in the URL so a view
 * can be shared by link and survives a reload. The Admission filter is the one whose rows are not
 * tickets — open issues the admission pass declines — and its read makes live GitHub calls, so it
 * polls only while this page is up.
 *
 * A lane on a project's card opens this page with the filter set to it
 * (`components/tickets/lane.ts`). Admitted and Retrying name no status, so under either the page
 * asks for the running tickets and narrows them to the lane.
 *
 * The tickets are cards or the table, as the reader last chose (`LayoutToggle`). Cards have no
 * column heads, so they bring a sort select; a phone always draws the list.
 */

import { useBoard, usePendingIssues, useTickets } from "../api/queries";
import type { TicketStatus } from "../api/types/tickets";
import { LayoutToggle, useLayout } from "../components/LayoutToggle";
import { ProjectPageState, useProjectRoute } from "../components/project";
import { AdmissionTable } from "../components/tickets/AdmissionTable";
import { ADMISSION, type TicketFilter, ticketStatus } from "../components/tickets/admissionFilter";
import { FleetRefresh } from "../components/tickets/FleetRefresh";
import { isRunningLane, laneOfTicket } from "../components/tickets/lane";
import { TicketCards } from "../components/tickets/TicketCards";
import { TicketFilters, type TicketSort, TicketTable } from "../components/tickets/TicketTable";
import {
  ErrorMessage,
  IconButton,
  PageHeader,
  Panel,
  Select,
  type SortOrder,
  staleSince,
  usePageTitle,
} from "../components/ui";
import { useIsPhone } from "../components/ui/media";
import { forgeHost, trackerHost } from "../forge";
import { useViewParams } from "../searchParams";

const TICKET_FILTERS = new Set<string>([
  "admitted",
  "running",
  "retrying",
  "waiting_gate",
  "blocked",
  "done",
  "exited",
  ADMISSION,
]);
const SORTS = new Set<string>(["updated", "runs", "cost"]);

/** The cards' sort: the table's sortable columns, by the same names. */
const CARD_SORTS: { value: TicketSort; label: string }[] = [
  { value: "updated", label: "Updated" },
  { value: "runs", label: "Runs" },
  { value: "cost", label: "Cost" },
];

/** The reader's last Cards or List, kept in the browser for every project's tickets. */
export const TICKETS_LAYOUT_KEY = "sf-ui:tickets-layout";

function useTicketsView() {
  const [params, update] = useViewParams();
  const status = params.get("status");
  const [sortKey, sortOrder] = (params.get("sort") ?? "").split("-");
  const page = Number(params.get("page") ?? "1");
  return {
    status: status && TICKET_FILTERS.has(status) ? (status as TicketFilter) : undefined,
    sort: sortKey && SORTS.has(sortKey) ? (sortKey as TicketSort) : null,
    order: (sortOrder === "asc" ? "asc" : "desc") as SortOrder,
    page: Number.isInteger(page) && page > 0 ? page : 1,
    // A new filter or sort starts from the first page, or it could land past the end.
    setStatus: (value: TicketFilter | undefined) => update({ status: value ?? null, page: null }),
    setSort: (key: TicketSort | null, order: SortOrder) =>
      update({ sort: key === null ? null : `${key}-${order}`, page: null }),
    setPage: (value: number) => update({ page: value > 1 ? String(value) : null }),
  };
}

export function ProjectTicketsPage() {
  const { projectId, query, project } = useProjectRoute();
  const view = useTicketsView();
  const onAdmission = view.status === ADMISSION;
  const tickets = useTickets(projectId, ticketStatus(view.status), undefined, !onAdmission);
  // Polled whether or not its filter is up: the option carries the count, and a count that only
  // appears once you press the option cannot tell you there is anything to press it for.
  const pending = usePendingIssues(projectId);
  // Admitted and Retrying are counted from the running tickets, polled for the same reason. Under
  // Running, Admitted or Retrying this is the list's own query.
  const running = useTickets(projectId, "running");
  const board = useBoard(projectId);
  const phone = useIsPhone();
  const [layout, setLayout] = useLayout(TICKETS_LAYOUT_KEY);
  usePageTitle(["Tickets", project?.name]);
  const lane = isRunningLane(view.status) ? view.status : null;

  if (!project) return <ProjectPageState projectId={projectId} query={query} />;
  const forge = forgeHost(project.ticket_source, project.settings, project.forge);
  const tracker = trackerHost(project);
  // Admission's rows are open issues, not tickets: it has the one layout.
  const offersLayout = !phone && !onAdmission;
  const asCards = offersLayout && layout === "cards";
  const Tickets = asCards ? TicketCards : TicketTable;

  // Counts for the filter come from the board, which is one grouped query rather than a request
  // per filter. It only covers open tickets, so "Done" is counted from the difference — less the
  // exited ones, which set `closed_at` too and would otherwise be absorbed into Done.
  const openByStatus = new Map<TicketStatus, number>();
  for (const cell of board.data?.cells ?? []) {
    openByStatus.set(cell.status, (openByStatus.get(cell.status) ?? 0) + cell.count);
  }
  const runningLanes = (running.data?.tickets ?? []).map(laneOfTicket);
  const counts = {
    all: project.ticket_count,
    admitted: runningLanes.filter((each) => each === "admitted").length,
    running: openByStatus.get("running") ?? 0,
    retrying: runningLanes.filter((each) => each === "retrying").length,
    waiting_gate: openByStatus.get("waiting_gate") ?? 0,
    blocked: openByStatus.get("blocked") ?? 0,
    done: project.ticket_count - project.open_ticket_count - project.exited_ticket_count,
    exited: project.exited_ticket_count,
    [ADMISSION]: pending.data?.length ?? 0,
  };

  const list = (
    <Tickets
      tickets={tickets.data?.tickets}
      only={lane === null ? undefined : (ticket) => laneOfTicket(ticket) === lane}
      tracker={tracker}
      forge={forge}
      isLoading={tickets.isPending || tickets.isPlaceholderData}
      isFiltered={view.status !== undefined}
      onClearFilter={() => view.setStatus(undefined)}
      splitsRunning={lane !== null}
      sort={view.sort}
      order={view.order}
      onSort={view.setSort}
      page={view.page}
      onSetPage={view.setPage}
    />
  );

  return (
    <div className="space-y-6">
      <PageHeader
        title="Tickets"
        actions={<FleetRefresh projectId={project.id} />}
        bottomBar={
          <>
            {/* First, as on the Projects page, so the controls a layout brings and takes away
                come after it. */}
            {offersLayout && <LayoutToggle value={layout} onChange={setLayout} />}
            <TicketFilters value={view.status} onChange={view.setStatus} counts={counts} />
            {asCards && (
              <span className="inline-flex items-center gap-1">
                <Select
                  aria-label="Sort tickets by"
                  width="medium"
                  value={view.sort ?? ""}
                  onChange={(event) => {
                    const next = event.target.value;
                    view.setSort(SORTS.has(next) ? (next as TicketSort) : null, view.order);
                  }}
                  options={[{ value: "", label: "Newest first" }, ...CARD_SORTS]}
                />
                {view.sort && (
                  <IconButton
                    icon={view.order === "asc" ? "sort-up" : "sort-down"}
                    label={view.order === "asc" ? "Sort descending" : "Sort ascending"}
                    appearance="default"
                    onClick={() => view.setSort(view.sort, view.order === "asc" ? "desc" : "asc")}
                  />
                )}
              </span>
            )}
          </>
        }
        staleSince={staleSince(query)}
      />
      {onAdmission ? (
        pending.error && !pending.data ? (
          <ErrorMessage
            error={pending.error}
            title="Couldn't load the open issues"
            onRetry={() => pending.refetch()}
          />
        ) : (
          // Titled, unlike the tickets: these rows are open issues, not the tickets the page's
          // title names.
          <Panel title="Awaiting admission" count={counts[ADMISSION]}>
            <AdmissionTable issues={pending.data} tracker={tracker} isLoading={pending.isPending} />
          </Panel>
        )
      ) : tickets.error && !tickets.data ? (
        <ErrorMessage
          error={tickets.error}
          title="Couldn't load the tickets"
          onRetry={() => tickets.refetch()}
        />
      ) : asCards ? (
        list
      ) : (
        <Panel>{list}</Panel>
      )}
    </div>
  );
}
