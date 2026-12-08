/** What a ticket source may read of the project's Git source. */

import type { ProjectDetail } from "../../api/types/projects";
import type { HostKind } from "./GitSourceFields";

export const isHostKind = (kind: string | null | undefined): kind is HostKind =>
  kind === "github" || kind === "gitlab";

/** Whether the Git source holds a connection a ticket source can use: GitHub's by its readiness
 *  row, GitLab's by its URL. A GitLab token may be the deployment's, which the page cannot see. */
export function gitSourceConnected(project: ProjectDetail, host: HostKind): boolean {
  if (host === "github") {
    return !project.readiness.some(
      (row) => row.key === "github_connection" && row.state === "blocked",
    );
  }
  const bag = (project.settings?.gitlab ?? {}) as Record<string, unknown>;
  return String(bag.base_url ?? "").trim() !== "";
}
