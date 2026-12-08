/**
 * The repository the project's work lands in, and what that repository must carry.
 *
 * Each form has its own submit and its own error, because each fails on its own. A reader without
 * `projects:manage` gets each form's values read-only, with no submit and no write-only field.
 *
 * What is wrong with a page's requirements is not said here. The page leads with it, in one box
 * above the body, with each fix as a button — the command to copy, the settings to open, the
 * labels to create (`PageMessages` in `RowMessage.tsx`).
 */

import { useQueryClient } from "@tanstack/react-query";
import { type ReactNode, useEffect, useState } from "react";
import { createPortal } from "react-dom";
import { useLocation } from "react-router-dom";
import { api } from "../../api/client";
import { ApiError } from "../../api/http";
import { keys } from "../../api/keys";
import { useCan } from "../../api/organizationQueries";
import {
  useProjectReadiness,
  usePutGitHubConnection,
  usePutSecret,
  usePutTicketSource,
  useUpdateProject,
} from "../../api/queries";
import type { ReadinessCheck, ReadinessItem } from "../../api/types/config";
import type { ProjectDetail } from "../../api/types/projects";
import { type ForgeHost, forgeHost, forgeName } from "../../forge";
import { useOrg } from "../../org";
import { ROLE_ICON } from "../../status";
import {
  Button,
  Code,
  cx,
  ErrorMessage,
  Form,
  FormFooter,
  Icon,
  LinkButton,
  SectionMessage,
  ServerText,
  useDismissible,
} from "../ui";
import {
  GITLAB_SECRET_LABELS,
  GitSourceFields,
  HOST_NAMES,
  type HostKind,
  issuesElsewhere,
  REPOSITORY_STORED,
  type Repositories,
  RepositoriesMoved,
  repoName,
  repoProblemOf,
  useGitSource,
} from "./GitSourceFields";
import { type GitHubReturn, leaveForGitHub, type Places, useGitHubReturn } from "./githubReturn";
import { gitSourceConnected } from "./gitSource";
import { INTRO, RemedyCommand } from "./RowMessage";
import { CHECKING, ROW_TITLES, UNCHECKED } from "./readiness";
import { RowState, Subsection } from "./Subsection";

/** The rules on the two branches the work moves through, one check per setting, each failing
 *  one beside the command that fixes it alone. */
function BranchProtectionBody({
  forge,
  protection,
  configRules,
}: {
  forge: ForgeHost;
  protection: ReadinessItem | undefined;
  configRules: ReadinessItem | undefined;
}) {
  const gitlab = forge.kind === "gitlab";
  // Numbered by what is shown: under `policy: ignored` the default branch has no row.
  const groups = [
    protection && {
      title: "Default branch",
      intro: `Branch protection makes sure a person approves every change before it reaches the default branch. Factorial opens the ${gitlab ? "merge requests" : "pull requests"}, so it can't approve them itself.`,
      row: protection,
      label: "Command to protect the branch",
    },
    configRules && {
      title: (
        <>
          Config branch <Code>factorial</Code>
        </>
      ),
      intro: "Config is synced from this branch, and the builder commits to it directly.",
      row: configRules,
      label: "Command to protect the factorial branch",
    },
  ].filter((group) => !!group);
  return (
    <div className="space-y-4">
      {/* No fix button, on purpose. Applying protection needs `administration: write`, which
          would let the App remove the control it is being checked against. */}
      <p className={INTRO}>
        {gitlab
          ? "GitLab applies these rules, and Factorial only reads them with the project's token, so each fix is a command you run with your own GitLab credentials."
          : "GitHub applies these rules, and the App only reads them. An App that can change branch protection can also remove it, so each fix is a command you run with your own GitHub credentials."}
      </p>
      {groups.map((group, index) => (
        <BranchChecks key={group.row.key} number={index + 1} {...group} />
      ))}
    </div>
  );
}

function BranchChecks({
  number,
  title,
  intro,
  row,
  label,
}: {
  number: number;
  title: ReactNode;
  intro: string;
  row: ReadinessItem;
  /** For the row's own command, shown while its settings could not be read one by one. */
  label: string;
}) {
  const checks = row.checks ?? [];
  return (
    <div data-branch-checks={row.key} className="space-y-2">
      <div className="space-y-1">
        <h4 className="text-heading-xs text-default">
          {number}. {title}
        </h4>
        <RowState row={row} />
      </div>
      <p className={INTRO}>{intro}</p>
      {checks.length > 0 ? (
        <ul className="divide-y divide-default rounded-md border border-default">
          {checks.map((check) => (
            <CheckItem key={check.key} check={check} />
          ))}
        </ul>
      ) : (
        row.remedy && <RemedyCommand remedy={row.remedy} label={label} />
      )}
    </div>
  );
}

function CheckItem({ check }: { check: ReadinessCheck }) {
  const icon = ROLE_ICON[check.passed ? "success" : "warning"];
  const failing = !check.passed;
  return (
    <li data-check={check.key} className="flex gap-2 px-3 py-2">
      <Icon
        glyph={icon.glyph}
        label={check.passed ? "Passes" : "Fails"}
        size="small"
        className={cx("mt-1", icon.ink)}
      />
      <div className="min-w-0 flex-1 space-y-1">
        <p className="text-body font-medium text-default">
          <ServerText text={check.title} />
        </p>
        <p className="text-body-sm text-subtle">
          <ServerText text={check.description} />
        </p>
        {failing && check.remedy && (
          <RemedyCommand remedy={check.remedy} label="Command to fix it" name={check.title} />
        )}
        {failing && check.link && (
          <LinkButton href={check.link} spacing="compact">
            Open on GitHub
          </LinkButton>
        )}
      </div>
    </li>
  );
}

const placesOf = (project: ProjectDetail): Places => ({
  code: project.github_repo,
  issues: project.ticket_source?.external_ref ?? null,
});

const codePlace = (repo: string) => `code:${repo.toLowerCase()}`;

const issuesPlace = (repo: string | null | undefined) => `issues:${repo?.toLowerCase() ?? ""}`;

/** Everything about the repository the project's work lands in: which host and repository, how
 *  Factorial connects to it, and what it must carry — the App's reach, the rules on its default
 *  and config branches, the CI, who may approve a gate. One page, set up first, because every
 *  other page reads through this connection. */
export function RepositorySetupBody({
  project,
  rows,
  messagesSlot,
}: {
  project: ProjectDetail;
  rows: ReadinessItem[];
  /** Where the form's messages go: the top of the page. Undefined renders them in place. */
  messagesSlot?: HTMLElement | null;
}) {
  const row = (key: ReadinessItem["key"]) => rows.find((each) => each.key === key);
  const access = row("app_access");
  const protection = row("branch_protection");
  const configRules = row("config_branch_rules");
  const ci = row("ci_workflows");
  const approvers = row("gate_approvers");
  const forge = forgeHost(project.ticket_source, project.settings, project.forge);
  const returned = useGitHubReturn();
  const [repo, setRepo] = useState(returned.draft?.repo || project.github_repo);
  // The checks read the saved repository, so they wait until the form holds it: a URL being typed
  // or edited is not yet the repository they describe.
  const typed = repoName(repo, forge.kind, forge.origin);
  // GitHub names are case-insensitive; GitLab paths are not.
  const saved =
    !repoProblemOf(repo, forge.kind, forge.origin) &&
    (forge.kind === "github"
      ? typed.toLowerCase() === project.github_repo.toLowerCase()
      : typed === project.github_repo);
  return (
    <div className="divide-y divide-default">
      <Subsection title="Repository and connection">
        <GitSourceForm
          project={project}
          access={access}
          webhook={row("github_webhook")}
          forge={forge}
          repo={repo}
          onRepo={setRepo}
          returned={returned}
          messagesSlot={messagesSlot}
        />
      </Subsection>
      {saved && (protection || configRules) && (
        <Subsection title="Branch protection">
          <BranchProtectionBody forge={forge} protection={protection} configRules={configRules} />
        </Subsection>
      )}
      {ci && (
        <Subsection title={ROW_TITLES.ci_workflows} row={ci}>
          <p className={INTRO}>
            This process waits for CI checks to pass. With no CI workflows in the repository, those
            steps never pass and every ticket times out there.
            {ci.state !== "ok" && " Add a CI workflow."}
          </p>
          {ci.state === "ok" && ci.detail && (
            <p className="text-body text-default">
              <ServerText text={ci.detail} />
            </p>
          )}
        </Subsection>
      )}
      {approvers && (
        <Subsection title={ROW_TITLES.gate_approvers} row={approvers}>
          <p className={INTRO}>
            A gate with <Code>approverPermission</Code> lets anyone holding that repository role
            approve it. When the branch it merges into also requires a code-owner review,{" "}
            {forgeName(forge)} refuses the merge until a code owner approves, and the gate waits and
            comments meanwhile.
          </p>
        </Subsection>
      )}
    </div>
  );
}

function GitSourceForm({
  project,
  access,
  webhook,
  forge,
  repo,
  onRepo,
  returned,
  messagesSlot,
}: {
  project: ProjectDetail;
  /** The `app_access` row: said under the field it is about, and only when it is not ready. */
  access: ReadinessItem | undefined;
  webhook: ReadinessItem | undefined;
  forge: ForgeHost;
  repo: string;
  onRepo: (repo: string) => void;
  returned: GitHubReturn;
  messagesSlot?: HTMLElement | null;
}) {
  const update = useUpdateProject(project.id);
  const putSecret = usePutSecret(project.id);
  const connect = usePutGitHubConnection(project.id);
  const putSource = usePutTicketSource(project.id);
  const client = useQueryClient();
  const org = useOrg();
  const { pathname } = useLocation();
  const probes = useProjectReadiness(project.id);
  const canManage = useCan("projects:manage");
  const source = useGitSource({
    projectId: project.id,
    initialHost: forge.kind === "gitlab" ? "gitlab" : "github",
    repo,
    settings: project.settings,
    secretNames: project.secret_names,
    ticketSource: project.ticket_source,
    codeRepository: project.github_repo,
    returned,
  });
  const [checking, setChecking] = useState(false);
  /** The `app_access` row a save's check returned, when the check had an answer. */
  const [reach, setReach] = useState<ReadinessItem | null>(null);
  /** Where a save found the project's repositories to be, when not where the form had them. */
  const [moved, setMoved] = useState<Repositories | null>(null);
  const [partial, setPartial] = useState(false);
  // Every place this form found the project at or put it, so one it did not is someone else's.
  // A trip to GitHub brings back where that was when it began.
  const [known, setKnown] = useState<Places>(() => returned.draft?.places ?? placesOf(project));
  // What a save puts the project through, until a read of it shows where that ended.
  const [passing, setPassing] = useState<string[]>([]);
  /** The GitLab secrets a save removed and did not replace, until a later save succeeds. */
  const [removed, setRemoved] = useState<string[]>([]);
  const [reached, dismissReached] = useDismissible(reach?.state === "ok" ? reach : null);
  const { gitlab, name, factorial } = source;
  const hostChanged = source.host !== forge.kind;
  const savedHost: HostKind = forge.kind === "gitlab" ? "gitlab" : "github";
  const otherHost = HOST_NAMES[savedHost === "gitlab" ? "github" : "gitlab"];
  // The API refuses a host change the same way: a project with history starts again as a new one.
  const hostFixedBy =
    project.ticket_count > 0
      ? `This project has tickets, so it stays on ${HOST_NAMES[savedHost]}. Create a new project for ${otherHost}.`
      : project.processes.length > 0
        ? `This project has processes synced from ${HOST_NAMES[savedHost]}, so it stays on ${HOST_NAMES[savedHost]}. Create a new project for ${otherHost}.`
        : project.active
          ? "Pause the project to change its host."
          : null;
  // The Factorial GitHub App's list may spell the stored name another way.
  const repoChanged = factorial
    ? source.repoPath.toLowerCase() !== project.github_repo.toLowerCase()
    : source.repoPath !== project.github_repo;
  // The connection route is the only writer of `settings.github`, so the form never sends it back.
  const { github: _github, ...settings } = project.settings ?? {};
  const settingsChanged = hostChanged || (gitlab && source.gitlabDraft.settingsChanged);
  // A held project is connected again by choosing the same repositories.
  const held =
    source.github.stored?.mode === "factorial" &&
    factorial &&
    !gitSourceConnected(project, "github");
  const changed = repoChanged || settingsChanged || source.connectionChanged || held;
  // With the Factorial GitHub App issues come from the code repository, so a moved one takes them.
  const issuesNow = hostChanged ? source.repoPath : project.ticket_source?.external_ref;
  const issuesMove =
    factorial &&
    source.proof.hasIssues &&
    project.ticket_source !== null &&
    source.issuesPath.toLowerCase() !== issuesNow?.toLowerCase();
  const here = placesOf(project);
  const drawn = [
    codePlace(known.code),
    issuesPlace(known.issues),
    ...passing,
    codePlace(source.repoPath),
    issuesPlace(source.issuesPath),
  ];
  const settled =
    codePlace(here.code) === codePlace(known.code) &&
    issuesPlace(here.issues) === issuesPlace(known.issues);
  useEffect(() => {
    if (settled && known) setPassing([]);
  }, [settled, known]);
  const movedBySomeone =
    factorial &&
    !(
      drawn.includes(codePlace(here.code)) &&
      (!source.proof.hasIssues || drawn.includes(issuesPlace(here.issues)))
    );
  // Each step awaits the one before, so the check after reads what was saved. A failed step is
  // rendered from its mutation's `error`, so its rejection only stops the save.
  const save = async () => {
    setReach(null);
    setMoved(null);
    setPartial(false);
    // A move of host puts the issues on the repository before they are put elsewhere.
    setPassing(hostChanged ? [...drawn, issuesPlace(source.repoPath)] : drawn);
    const ended: Places = {
      code: source.repoPath,
      issues: issuesMove
        ? source.issuesPath
        : hostChanged && here.issues !== null
          ? source.repoPath
          : here.issues,
    };
    let stored = false;
    // A step this save skips would otherwise keep the error of an earlier one.
    update.reset();
    putSource.reset();
    connect.reset();
    putSecret.reset();
    const connection = source.connection();
    let gone: string[] = [];
    const moveIssues = async () => {
      await putSource.mutateAsync({
        kind: "github",
        external_ref: source.issuesPath,
        webhook_secret_ref: hostChanged
          ? null
          : (project.ticket_source?.webhook_secret_ref ?? null),
      });
      stored = true;
    };
    try {
      // The API refuses to move issues under open tickets, so on the same host that goes first: a
      // repository stored before the refusal would hold the project. A host change is checked
      // against the stored host, so its move follows the update.
      if (issuesMove && !hostChanged) await moveIssues();
      if (repoChanged || settingsChanged) {
        const patched = await update.mutateAsync({
          ...(repoChanged && { github_repo: source.repoPath }),
          ...(settingsChanged && { settings: { ...settings, ...source.settingsFor() } }),
        });
        stored ||= repoChanged;
        // Said until each is stored again: one typed here may still be refused below.
        gone = patched.removed_secrets ?? [];
        setRemoved((before) => [...new Set([...before, ...gone])]);
      }
      if (issuesMove && hostChanged) await moveIssues();
      if (connection) {
        try {
          await connect.mutateAsync(connection);
        } catch (error) {
          if (factorial) await showProject(error);
          throw error;
        }
      }
      for (const [secret, value] of source.secrets()) {
        await putSecret.mutateAsync({ name: secret, value });
        gone = gone.filter((name) => name !== secret);
        setRemoved((before) => before.filter((name) => name !== secret));
      }
      setRemoved(gone);
      source.clearSecrets();
    } catch {
      setPartial(factorial && stored);
      return;
    }
    setKnown(ended);
    setPassing([...drawn, codePlace(here.code), issuesPlace(here.issues)]);
    setChecking(true);
    // `cancelRefetch: false` joins a refetch the save's own invalidation started.
    const checked = await probes.refetch({ cancelRefetch: false });
    setChecking(false);
    // A failed check is the page's to say, and a row nobody checked has nothing to report.
    if (checked.isError) return;
    const row = checked.data?.readiness.find((own) => own.key === "app_access");
    // A copy, since an unchanged answer is the cached object a closed message stays closed on.
    if (row && row.state !== "unknown") setReach({ ...row });
  };
  /** A conflict: another member moved the project's repositories. */
  const showProject = async (error: unknown) => {
    client.invalidateQueries({ queryKey: keys.githubApp });
    client.invalidateQueries({ queryKey: keys.project(project.id) });
    if (!(error instanceof ApiError) || error.status !== 409) return;
    const now = await api.getProject(project.id).catch(() => null);
    if (!now) return;
    const found = { repo: now.github_repo, issues: issuesElsewhere(now) };
    setMoved(source.drawnAs(found) ? null : found);
  };
  const saveError = update.error ?? putSource.error ?? connect.error ?? putSecret.error;
  const removedNames = removed.map((name) => GITLAB_SECRET_LABELS[name] ?? name).join(", ");
  const messages = (
    <>
      <ErrorMessage error={saveError} title="Couldn't save the Git source">
        {partial ? REPOSITORY_STORED : undefined}
      </ErrorMessage>
      <RepositoriesMoved
        at={
          moved ??
          (movedBySomeone ? { repo: project.github_repo, issues: issuesElsewhere(project) } : null)
        }
      />
      {removed.length > 0 && (
        <SectionMessage
          appearance="warning"
          title={gitlab ? "The GitLab server changed" : "The project left GitLab"}
        >
          {gitlab
            ? `Factorial removed what was stored for the old server: ${removedNames}. Enter the new server's.`
            : `Factorial removed what was stored for GitLab: ${removedNames}.`}
        </SectionMessage>
      )}
      {reach && reach.state !== "ok" && (
        <SectionMessage
          appearance={reach.state === "blocked" ? "error" : "warning"}
          title={`Saved, but Factorial can't reach ${name}: ${reach.summary}`}
        >
          The note under the repository says what to fix.
        </SectionMessage>
      )}
      {reached && (
        <SectionMessage
          appearance="success"
          title={`Saved. Factorial can reach ${name}.`}
          onDismiss={dismissReached}
        >
          <ServerText text={reached.summary} />
        </SectionMessage>
      )}
      {!gitlab && webhook?.summary === "not needed" && webhook.detail && (
        <SectionMessage appearance="information">
          <ServerText text={webhook.detail} />
        </SectionMessage>
      )}
    </>
  );
  return (
    <Form
      // Enter in a read-only field still submits the form.
      onSubmit={() => {
        if (canManage) void save();
      }}
      validate={source.check}
      className="space-y-4"
    >
      {({ attempted }) => (
        <>
          {messagesSlot === undefined
            ? messages
            : messagesSlot && createPortal(messages, messagesSlot)}
          <GitSourceFields
            source={source}
            repo={repo}
            onRepo={onRepo}
            canManage={canManage}
            attempted={attempted}
            hostFixed={hostFixedBy !== null}
            hostHelp={
              canManage && hostFixedBy
                ? hostFixedBy
                : hostChanged && project.ticket_source
                  ? `Saving moves the ticket source to ${name} Issues on this repository.`
                  : undefined
            }
            repoNote={access && !hostChanged && <AccessNote row={access} />}
            onSignIn={(install) =>
              leaveForGitHub(
                org,
                pathname,
                {
                  name: "",
                  description: "",
                  created: null,
                  repo: source.repoPath,
                  places: known,
                },
                install,
              )
            }
          />
          {canManage && (
            <FormFooter>
              <Button
                type="submit"
                appearance="primary"
                isDisabled={!changed}
                isLoading={
                  update.isPending ||
                  putSource.isPending ||
                  connect.isPending ||
                  putSecret.isPending ||
                  checking
                }
              >
                Save
              </Button>
            </FormFooter>
          )}
        </>
      )}
    </Form>
  );
}

/** Whether the App can reach the repository, under the field that names it — and nothing at all
 *  when it can. A placeholder for a probe still on its way says nothing either. */
function AccessNote({ row }: { row: ReadinessItem }) {
  if (row.state === "ok" || row.summary === CHECKING || row.summary === UNCHECKED) return null;
  if (row.state === "unknown") {
    return (
      <div className="pt-2">
        <RowState row={row} />
      </div>
    );
  }
  const icon = ROLE_ICON[row.state === "blocked" ? "danger" : "warning"];
  return (
    <div data-access-note className="flex items-start gap-1.5 pt-2 text-body-sm">
      <Icon glyph={icon.glyph} size="small" className={cx("mt-0.5", icon.ink)} />
      <div className="min-w-0 space-y-2">
        <p className="text-default">
          <ServerText text={row.detail ?? row.summary} />
        </p>
        {row.checks && row.checks.length > 1 && (
          <ul className="space-y-0.5" data-access-repos>
            {row.checks.map((check) => (
              <li key={check.key} className="flex items-center gap-1.5">
                <Icon
                  glyph={check.passed ? "status-success" : "status-error"}
                  label={check.passed ? "Reachable" : "Not in reach"}
                  size="small"
                  className={check.passed ? "text-icon-success" : "text-icon-danger"}
                />
                <Code>{check.title}</Code>
                <span className="text-subtle">{check.description}</span>
              </li>
            ))}
          </ul>
        )}
        {row.link && (
          <LinkButton href={row.link} spacing="compact">
            Open installation settings
          </LinkButton>
        )}
      </div>
    </div>
  );
}
