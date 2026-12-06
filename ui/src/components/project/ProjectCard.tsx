/**
 * One project on the Projects page: which project it is, what it delivers and costs, and where
 * its tickets are now.
 *
 * The figures are the dashboard's own, in its words, and the status view is the project's band
 * of the factory board, so the card agrees with both pages it leads to. A click anywhere opens
 * the project; a lane of the status view opens the project's tickets, filtered to that lane.
 */

import { Link } from "react-router-dom";
import { forgeHost } from "../../forge";
import { formatCost, formatPerWeek, NO_VALUE } from "../../format";
import { AdmissionLozenge } from "../configuration/AdmissionLozenge";
import { RepoLink } from "../configuration/RepoLink";
import { DoneSparkline } from "../dashboard/DoneSparkline";
import { MiniBand } from "../factory-board";
import { useRowLink } from "../rowLink";
import { LANE_FILTER } from "../tickets/lane";
import { cx, RelativeTime, StatTile } from "../ui";
import { projectHref, projectTicketsHref } from "./place";
import type { ProjectRow, ReadState } from "./projectRows";

export function ProjectCard({
  row,
  usageState,
  boardState,
}: {
  row: ProjectRow;
  usageState: ReadState;
  boardState: ReadState;
}) {
  const { project, usage } = row;
  const href = projectHref(project.id);
  const link = useRowLink(href);
  const velocity = usage?.velocity_per_week ?? null;
  const sumsLoading = usageState === "loading";
  return (
    // biome-ignore lint/a11y/useKeyWithClickEvents: the name's own link is the keyboard's way in; this repeats it for a mouse
    <li
      onClick={link.onClick}
      className={cx(
        "flex min-w-0 flex-col rounded-lg border border-default bg-surface transition-colors hover:bg-surface-hovered",
        link.className,
      )}
    >
      <div className="flex flex-1 flex-col gap-1 px-4 pt-3 pb-4">
        <div className="flex items-start justify-between gap-3">
          <span className="flex min-w-0 items-start gap-1">
            <h2 className="min-w-0 text-heading-sm break-words">
              <Link to={href} className="hover:underline">
                {project.name}
              </Link>
            </h2>
            <RepoLink
              size="sm"
              repo={project.github_repo}
              forge={forgeHost(project.ticket_source, project.settings, project.forge)}
            />
          </span>
          <AdmissionLozenge active={project.active} />
        </div>
        {project.description && (
          <p className="line-clamp-2 pt-1 text-body-sm text-subtle">{project.description}</p>
        )}
      </div>
      <div className="grid grid-cols-2 gap-x-4 gap-y-3 border-t border-default px-4 py-3">
        <StatTile
          spacing="compact"
          label="Velocity"
          value={velocity === null ? null : formatPerWeek(velocity)}
          aside={
            usage && velocity !== null && <DoneSparkline weeks={usage.done_by_week} size="row" />
          }
          // The line is held when there is nothing to say on it, so every card is one height
          // and the lanes line up across a row of them.
          caption={usage && velocity !== null ? `${usage.done} done all time` : " "}
          isLoading={sumsLoading}
        />
        <StatTile
          spacing="compact"
          label="Spend"
          value={
            usage && Number(usage.cost_usd) > 0
              ? formatCost(usage.cost_usd, usage.cost_estimated)
              : null
          }
          isLoading={sumsLoading}
        />
      </div>
      <div className="space-y-2 border-t border-default px-4 py-3">
        <div className="flex items-baseline justify-between gap-3 text-body-sm">
          <span className="text-subtle">
            Tickets
            {boardState === "ready" && <span className="text-default"> · {row.open} open</span>}
          </span>
          <span className="text-subtlest">
            Last run {sumsLoading ? NO_VALUE : <RelativeTime iso={usage?.last_run_at} />}
          </span>
        </div>
        <MiniBand
          nodes={row.nodes}
          project={project.name}
          hrefOf={(lane) => `${projectTicketsHref(project.id)}?status=${LANE_FILTER[lane]}`}
          isLoading={boardState !== "ready"}
        />
      </div>
    </li>
  );
}
