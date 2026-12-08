/**
 * Which runtime each process runs on.
 *
 * Each form has its own submit and its own error, because each fails on its own. A reader without
 * `projects:manage` gets each form's values read-only, with no submit and no write-only field.
 *
 * What is wrong with a page's requirements is not said here. The page leads with it, in one box
 * above the body, with each fix as a button — the command to copy, the settings to open, the
 * labels to create (`PageMessages` in `RowMessage.tsx`).
 */

import { useCan } from "../../api/organizationQueries";
import { useRuntimes } from "../../api/queries";
import type { ProjectDetail } from "../../api/types/projects";
import { unpermitted } from "../process/commitGate";
import { processFilePath, RuntimeSwitch } from "../process/RuntimeSwitch";
import { Button, Code, ErrorMessage, Icon, LinkButton, ServerText } from "../ui";
import { listSetting, RUNTIME_ALLOWLIST, usePermitChange } from "./PermitsBody";
import { INTRO } from "./RowMessage";

export function RuntimeBody({ project }: { project: ProjectDetail }) {
  const verdicts = new Map(
    project.readiness.filter((row) => row.key === "runtime").map((row) => [row.process, row]),
  );
  const canManage = useCan("projects:manage");
  const canRuntimes = useCan("runtimes:manage");
  const runtimes = useRuntimes({ enabled: canRuntimes });
  const permits = usePermitChange(project.id);
  const allowed = listSetting(project.settings, RUNTIME_ALLOWLIST);
  // An E2B runtime this project does not permit: every spawn naming it is refused until an
  // operator allows it, which is one click here rather than a trip through the API.
  const needsPermit = (slug: string | null) =>
    canManage && slug !== null && unpermitted([slug], runtimes.data ?? [], allowed).length > 0;
  return (
    <div className="space-y-3 p-4">
      <p className={INTRO}>
        Each process picks a runtime in its process file (<Code>runtime:</Code>). To run, the
        runtime must exist and be signed in. A cloud sandbox runtime must also be permitted here. A
        runtime problem stops only the processes that use it.
      </p>
      <ul className="divide-y divide-default rounded-md border border-default">
        {project.processes.map(({ process_key }) => {
          const verdict = verdicts.get(process_key);
          return (
            <li key={process_key} className="space-y-1 px-3 py-2">
              <div className="flex items-center justify-between gap-3">
                <Code>{process_key}</Code>
                {verdict ? (
                  <span className="inline-flex items-center gap-1 text-body-sm">
                    <Icon
                      glyph={verdict.state === "ok" ? "status-success" : "status-error"}
                      label={verdict.state === "ok" ? "Ready" : "Cannot run"}
                      className={verdict.state === "ok" ? "text-icon-success" : "text-icon-danger"}
                    />
                    {verdict.runtime_slug}
                  </span>
                ) : (
                  <span className="text-body-sm text-subtle">None</span>
                )}
              </div>
              {verdict?.detail && (
                <p className="text-body-sm text-subtle">
                  <ServerText text={verdict.detail} />
                </p>
              )}
              {verdict?.missing_runtime && canManage && canRuntimes && (
                <RuntimeSwitch
                  projectId={project.id}
                  processKey={process_key}
                  path={processFilePath(process_key)}
                  missingSlug={verdict.missing_runtime}
                />
              )}
              {verdict && needsPermit(verdict.runtime_slug) && (
                <div className="flex justify-end">
                  <Button
                    isLoading={permits.isPending}
                    onClick={() =>
                      permits.apply(
                        { runtime_allowlist: { add: [verdict.runtime_slug ?? ""] } },
                        `Permitted ${verdict.runtime_slug}`,
                        `Process ${verdict.process} can now run on it.`,
                      )
                    }
                  >
                    Permit {verdict.runtime_slug} on this project
                  </Button>
                </div>
              )}
            </li>
          );
        })}
      </ul>
      <ErrorMessage error={permits.error} />
      {canRuntimes && (
        <div className="flex justify-end">
          <LinkButton to="/runtimes">Manage runtimes</LinkButton>
        </div>
      )}
    </div>
  );
}
