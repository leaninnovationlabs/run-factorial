/**
 * The Projects page as a list: the same projects and figures as the cards. A wider screen draws
 * it when the reader chooses List, and its column heads sort it.
 *
 * A phone always draws it: a card with its status view is too tall for a phone's list of
 * projects, and the Overview leaves its board off a phone for the same reason. `DataTable` draws
 * these rows stacked there, and its own select carries the sort.
 */

import { Link } from "react-router-dom";
import { forgeHost } from "../../forge";
import { figureSizers, formatCost, formatPerWeek, NO_VALUE } from "../../format";
import { AdmissionLozenge } from "../configuration/AdmissionLozenge";
import { RepoLink } from "../configuration/RepoLink";
import { DoneSparkline } from "../dashboard/DoneSparkline";
import { type Column, DataTable, Metric, RelativeTime, Skeleton, type SortOrder } from "../ui";
import { projectHref } from "./place";
import type { ProjectRow, ProjectSort, ReadState } from "./projectRows";

type Key = "name" | "admission" | ProjectSort;

const HEAD: Column<Key>[] = [
  { key: "name", content: "Name" },
  { key: "admission", content: "Admission" },
  { key: "open", content: "Open tickets", isSortable: true },
  { key: "velocity", content: "Velocity", isSortable: true },
  { key: "spend", content: "Spend", isSortable: true },
  { key: "lastRun", content: "Last run", isSortable: true },
];

const nothing = <span className="text-subtlest">{NO_VALUE}</span>;

const spendOf = (row: ProjectRow) =>
  row.usage && Number(row.usage.cost_usd) > 0
    ? formatCost(row.usage.cost_usd, row.usage.cost_estimated)
    : null;

export function ProjectList({
  rows,
  usageState,
  boardState,
  sort,
  order,
  onSort,
}: {
  rows: ProjectRow[];
  usageState: ReadState;
  boardState: ReadState;
  sort: ProjectSort | null;
  order: SortOrder;
  onSort: (sort: ProjectSort, order: SortOrder) => void;
}) {
  const sizers = figureSizers(rows.flatMap((row) => spendOf(row) ?? []));
  const sum = (cell: React.ReactNode) =>
    usageState === "loading" ? <Skeleton width="4rem" /> : cell;
  return (
    <DataTable
      label="Projects"
      head={HEAD}
      rows={rows}
      rowKey={(row) => row.project.id}
      rowHref={(row) => projectHref(row.project.id)}
      sortKey={sort ?? undefined}
      sortOrder={order}
      onSort={(key, next) => onSort(key as ProjectSort, next)}
      stack={{ title: "name", aside: "admission", meta: ["open", "velocity", "spend", "lastRun"] }}
      emptyView={null}
      cells={(row) => {
        const { project, usage } = row;
        const spend = spendOf(row);
        return {
          name: (
            <div className="min-w-0">
              <Link to={projectHref(project.id)} className="font-medium hover:underline">
                {project.name}
              </Link>
              {project.description && (
                <p className="text-body-sm text-subtle">{project.description}</p>
              )}
              <RepoLink
                repo={project.github_repo}
                forge={forgeHost(project.ticket_source, project.settings, project.forge)}
              />
            </div>
          ),
          admission: <AdmissionLozenge active={project.active} />,
          open:
            boardState === "ready" ? (
              <span className="whitespace-nowrap">
                {row.open}
                {row.waiting > 0 && (
                  <span className="text-subtle"> · {row.waiting} waiting on people</span>
                )}
              </span>
            ) : (
              nothing
            ),
          velocity: sum(
            usage && usage.velocity_per_week !== null ? (
              <span className="inline-flex items-center gap-2 whitespace-nowrap">
                <DoneSparkline weeks={usage.done_by_week} size="row" />
                {formatPerWeek(usage.velocity_per_week)}
              </span>
            ) : (
              nothing
            ),
          ),
          spend: sum(
            spend ? (
              <Metric label="Spend" labelHidden figureSizers={sizers}>
                {spend}
              </Metric>
            ) : (
              nothing
            ),
          ),
          lastRun: sum(<RelativeTime iso={usage?.last_run_at} />),
        };
      }}
    />
  );
}
