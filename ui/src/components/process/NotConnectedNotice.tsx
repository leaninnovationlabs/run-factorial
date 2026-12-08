import type { ReadinessItem } from "../../api/types/config";
import type { ProjectDetail } from "../../api/types/projects";
import { DOCS } from "../../docs";
import { configurationHref } from "../project/place";
import { Code, SectionMessage, ServerText } from "../ui";

/** Why nothing here works yet, said once with its fix: the process config lives on a branch of
 *  the repository, and without a working connection Factorial can read, sync and commit none of
 *  it. */
export function NotConnectedNotice({
  project,
  canManage,
  unreachable,
}: {
  project: ProjectDetail;
  canManage: boolean;
  unreachable?: ReadinessItem;
}) {
  const gitSource = configurationHref(project.id, "repository-setup");
  return (
    <div className="border-b border-default p-4">
      <SectionMessage
        appearance="error"
        title={
          unreachable
            ? "Fix the GitHub connection before you edit the process"
            : "Connect this project to GitHub"
        }
        actions={[
          ...(canManage
            ? [{ text: unreachable ? "Open Git source" : "Connect GitHub", to: gitSource }]
            : []),
          ...(unreachable ? [] : [{ text: "GitHub App guide", href: `${DOCS}/github-app/` }]),
        ]}
      >
        {unreachable ? (
          <>
            Factorial reads and commits the process config on the <Code>factorial</Code> branch of{" "}
            <Code>{project.github_repo}</Code>, and GitHub refuses this project's connection:{" "}
            <ServerText text={unreachable.summary} />. Fix it under Settings, Git source, then edit
            the process here.
            {!canManage && " Ask a project admin to fix it."}
          </>
        ) : (
          <>
            Factorial reads the process config from the <Code>factorial</Code> branch of{" "}
            <Code>{project.github_repo}</Code>, and this project has no GitHub connection yet.
            Connect it with a GitHub App or a token under Settings, Git source. Then sync a process,
            or write one with Edit config.
            {!canManage && " Ask a project admin to connect it."}
          </>
        )}
      </SectionMessage>
    </div>
  );
}
