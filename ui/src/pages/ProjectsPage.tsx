/**
 * The Projects page: a card for each project of the organization, saying which project it is,
 * what it delivers and costs, and where its tickets are now.
 *
 * Three reads, none waiting for another. The list says who the projects are and polls, because
 * admission changes under it. The board's read, the Overview's own, fills each card's status
 * view. The sums are read once, as the project dashboard reads its own (`useProjectsUsage`).
 *
 * The reader chooses cards or a list (`LayoutToggle`), and the browser keeps the choice. The list
 * sorts by its column heads, so the sort select goes with the cards. A phone always draws the
 * list (docs/design-system.md, "Phone width").
 */

import { useMemo, useState } from "react";
import { useCan } from "../api/organizationQueries";
import { useOverview, useProjects, useProjectsUsage } from "../api/queries";
import { ActiveFilter, shows, useActiveView } from "../components/configuration/ActiveFilter";
import { type IssueNode, toBoard } from "../components/factory-board";
import { LayoutToggle, useLayout } from "../components/LayoutToggle";
import { ProjectCard } from "../components/project/ProjectCard";
import { ProjectList } from "../components/project/ProjectList";
import {
  COMPARE_PROJECTS,
  isProjectSort,
  PROJECT_SORTS,
  type ProjectRow,
  type ProjectSort,
  projectRow,
  readState,
  SORT_READS,
} from "../components/project/projectRows";
import {
  CreateProjectButton,
  RuntimeFirstMessage,
  useRuntimeReadiness,
} from "../components/runtimes/RuntimeFirst";
import { FleetRefresh } from "../components/tickets/FleetRefresh";
import {
  Button,
  EmptyState,
  ErrorMessage,
  Icon,
  IconButton,
  InlineMessage,
  PageHeader,
  Panel,
  Select,
  Skeleton,
  type SortOrder,
  staleSince,
  TextField,
  usePageTitle,
  useStableOrder,
} from "../components/ui";
import { useIsPhone } from "../components/ui/media";
import { useViewParams } from "../searchParams";

/** A filter is worth its row only once the list is longer than a glance. */
const FILTER_FROM = 10;

/** The reader's last All / Active / Paused, kept in the browser (`useActiveView`). */
export const PROJECTS_SHOW_KEY = "sf-ui:projects-show";

/** The reader's last Cards or List, kept in the browser. */
export const PROJECTS_LAYOUT_KEY = "sf-ui:projects-layout";

/** The sort, kept in the address as `?sort=spend-desc`. One the page does not offer is dropped. */
function useProjectsSort() {
  const [params, update] = useViewParams();
  const [key, direction] = (params.get("sort") ?? "").split("-");
  const order: SortOrder = direction === "asc" ? "asc" : "desc";
  return {
    sort: isProjectSort(key) ? key : null,
    order,
    setSort: (next: ProjectSort | null, nextOrder: SortOrder = order) =>
      update({ sort: next === null ? null : `${next}-${nextOrder}` }),
  };
}

export function ProjectsPage() {
  const query = useProjects();
  const board = useOverview();
  const usage = useProjectsUsage();
  const canCreate = useCan("projects:manage");
  const readiness = useRuntimeReadiness();
  const blocked = canCreate && readiness !== "ready";
  const phone = useIsPhone();
  const [filter, setFilter] = useState("");
  const [admission, setAdmission] = useActiveView(PROJECTS_SHOW_KEY);
  const { sort, order, setSort } = useProjectsSort();
  const [layout, setLayout] = useLayout(PROJECTS_LAYOUT_KEY);
  const asCards = !phone && layout === "cards";
  usePageTitle(["Projects"]);

  const all = query.data;
  const count = all?.length ?? 0;
  const usageState = readState(usage);
  const boardState = readState(board);

  const rows = useMemo(() => {
    if (!all) return undefined;
    const nodes = new Map<number, IssueNode[]>();
    for (const node of board.data ? toBoard(board.data).nodes : []) {
      const held = nodes.get(node.projectId);
      if (held) held.push(node);
      else nodes.set(node.projectId, [node]);
    }
    const sums = new Map((usage.data?.projects ?? []).map((row) => [row.project_id, row]));
    return all.map((project) =>
      projectRow(project, sums.get(project.id), nodes.get(project.id) ?? []),
    );
  }, [all, board.data, usage.data]);

  const by = sort ? COMPARE_PROJECTS[sort] : null;
  const compare = by && (order === "asc" ? by : (a: ProjectRow, b: ProjectRow) => by(b, a));
  // A ranking made before its read lands would rank every project as having nothing, and a
  // stable order would then hold it. So the read's arrival is part of what was asked for.
  const canRank = sort && (SORT_READS[sort] === "usage" ? usageState : boardState) === "ready";
  // Every project is ranked, and the view narrows afterwards: ranked after it, a project that
  // a wider view brings back would have no place in the sort and fall to the end.
  const ranked = useStableOrder(
    rows,
    (row) => row.project.id,
    compare,
    `${sort}-${order}-${canRank}`,
  );
  const needle = filter.trim().toLowerCase();
  const ordered = ranked?.filter(
    ({ project }) =>
      shows(admission, project.active) &&
      (!needle ||
        `${project.name} ${project.github_repo} ${project.description ?? ""}`
          .toLowerCase()
          .includes(needle)),
  );

  const doneDays = board.data?.done_days ?? 7;

  return (
    <div className="space-y-6">
      <PageHeader
        title="Projects"
        actions={
          <div className="flex max-w-3xl flex-wrap items-center justify-end gap-2">
            <FleetRefresh />
            {canCreate && <CreateProjectButton blocked={blocked} iconBefore="plus" />}
          </div>
        }
        bottomBar={
          <>
            {/* First, so the controls a layout brings and takes away come after it and never
                move it. */}
            {!phone && <LayoutToggle value={layout} onChange={setLayout} />}
            <ActiveFilter value={admission} onChange={setAdmission} projects={all ?? []} />
            {/* A list sorts by its column heads, and a phone's by its own select. */}
            {asCards && (
              <span className="inline-flex items-center gap-1">
                <Select
                  aria-label="Sort by"
                  width="medium"
                  value={sort ?? ""}
                  onChange={(event) =>
                    setSort(isProjectSort(event.target.value) ? event.target.value : null)
                  }
                  options={[{ value: "", label: "Default order" }, ...PROJECT_SORTS]}
                />
                {sort && (
                  <IconButton
                    icon={order === "asc" ? "sort-up" : "sort-down"}
                    label={order === "asc" ? "Sort descending" : "Sort ascending"}
                    appearance="default"
                    onClick={() => setSort(sort, order === "asc" ? "desc" : "asc")}
                  />
                )}
              </span>
            )}
            {count > FILTER_FROM && (
              <div className="w-72">
                <TextField
                  label="Filter projects"
                  labelHidden
                  placeholder="Filter by name or repository"
                  value={filter}
                  onChange={(event) => setFilter(event.target.value)}
                  elemBeforeInput={<Icon glyph="search" />}
                />
              </div>
            )}
            <InlineMessage
              iconLabel="How the figures are counted"
              title="How the figures are counted"
              secondaryText="Velocity and spend are all time"
            >
              Velocity, done and spend count a project's whole life, as its dashboard does. The bars
              are the tickets done in each of the last 8 weeks. The squares are the project's
              tickets now, one square for each ticket, in the Overview's lanes. Done holds the
              tickets closed in the last {doneDays} days. A cost marked ~ is an estimate at list
              rates.
            </InlineMessage>
          </>
        }
        staleSince={staleSince(query)}
      />

      {blocked && <RuntimeFirstMessage readiness={readiness} />}

      {query.error && !all ? (
        <ErrorMessage
          error={query.error}
          title="Couldn't load the projects"
          onRetry={() => query.refetch()}
        />
      ) : (
        <>
          {/* Neither read holds the page up: a card says who the project is without them. */}
          {usageState === "failed" && (
            <ErrorMessage
              error={usage.error}
              title="Couldn't load the figures"
              onRetry={() => usage.refetch()}
            />
          )}
          {boardState === "failed" && (
            <ErrorMessage
              error={board.error}
              title="Couldn't load the tickets"
              onRetry={() => board.refetch()}
            />
          )}
          {ordered === undefined ? (
            <ul aria-label="Projects" aria-busy="true" className={GRID}>
              {["first", "second", "third"].map((key) => (
                <li key={key}>
                  <Skeleton height="17rem" className="rounded-lg" />
                </li>
              ))}
            </ul>
          ) : ordered.length === 0 ? (
            <Panel>
              {count === 0 ? (
                <EmptyState
                  header="No projects yet"
                  // While blocked, the message above the cards is the way forward.
                  description={
                    blocked
                      ? undefined
                      : canCreate
                        ? "Create one to connect Factorial to a repository."
                        : "An admin creates the organization's projects."
                  }
                  primaryAction={canCreate && !blocked && <CreateProjectButton />}
                />
              ) : (
                <EmptyState
                  header="No projects match this filter"
                  primaryAction={
                    <Button
                      onClick={() => {
                        setFilter("");
                        setAdmission("all");
                      }}
                    >
                      Clear filters
                    </Button>
                  }
                />
              )}
            </Panel>
          ) : !asCards ? (
            <Panel>
              <ProjectList
                rows={ordered}
                usageState={usageState}
                boardState={boardState}
                sort={sort}
                order={order}
                onSort={setSort}
              />
            </Panel>
          ) : (
            <ul aria-label="Projects" className={GRID}>
              {ordered.map((row) => (
                <ProjectCard
                  key={row.project.id}
                  row={row}
                  usageState={usageState}
                  boardState={boardState}
                />
              ))}
            </ul>
          )}
        </>
      )}
    </div>
  );
}

/** As many cards across as the page has room for, never narrower than the six lane names need.
 *  The page's width and not the window's: the assistant docked beside it leaves fewer across. */
const GRID = "grid grid-cols-[repeat(auto-fill,minmax(23rem,1fr))] gap-4";
