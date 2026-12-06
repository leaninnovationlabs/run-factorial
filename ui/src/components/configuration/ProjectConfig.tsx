/**
 * The bodies of the configuration pages: the project, the repository its work lands in and what
 * that repository must carry, where its tickets come from, which runtime each process runs on.
 * `ReadinessLedger` provides the geography; each body here is one page's forms.
 *
 * Each form has its own submit and its own error, because each fails on its own. A reader without
 * `projects:manage` gets each form's values read-only, with no submit and no write-only field.
 *
 * What is wrong with a page's requirements is not said here. The page leads with it, in one box
 * above the body, with each fix as a button — the command to copy, the settings to open, the
 * labels to create (`PageMessages` in `RowMessage.tsx`). The secrets body is `SecretsBody.tsx`.
 */

import { useQueryClient } from "@tanstack/react-query";
import { type ReactNode, useEffect, useState } from "react";
import { createPortal } from "react-dom";
import { Link, useLocation } from "react-router-dom";
import { ApiError, api } from "../../api/client";
import { keys } from "../../api/keys";
import { useCan } from "../../api/organizationQueries";
import {
  useProjectLabels,
  useProjectReadiness,
  usePutGitHubConnection,
  usePutSecret,
  usePutTicketSource,
  useRuntimes,
  useTrackers,
  useUpdateProject,
} from "../../api/queries";
import type {
  GitHubMode,
  ProjectDetail,
  ReadinessCheck,
  ReadinessItem,
  TrackerOut,
} from "../../api/types";
import { type ForgeHost, forgeHost, forgeName } from "../../forge";
import { formatRelative } from "../../format";
import { useOrg } from "../../org";
import { ROLE_ICON } from "../../status";
import { unpermitted } from "../process/commitGate";
import { processFilePath, RuntimeSwitch } from "../process/RuntimeSwitch";
import { configurationHref } from "../project/place";
import {
  Button,
  Code,
  cx,
  EmptyState,
  ErrorMessage,
  Form,
  FormFooter,
  Icon,
  LinkButton,
  SectionMessage,
  SegmentedControl,
  Select,
  ServerText,
  TextArea,
  TextField,
  useDismissible,
} from "../ui";
import {
  GITLAB_SECRET_LABELS,
  GITLAB_WEBHOOK_SECRET,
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
import { filterLabels, type LabelFilter, labelCounts } from "./labelFilter";
import { listSetting, RUNTIME_ALLOWLIST, usePermitChange } from "./PermitsBody";
import { RepositoryPicker } from "./RepositoryList";
import { FIELD_WIDTH, INTRO, RemedyCommand } from "./RowMessage";
import { CHECKING, ROW_TITLES, readinessOf, UNCHECKED } from "./readiness";
import { TrackerConnectionForm } from "./TrackerConnectionForm";
import { TrackerUsersEditor } from "./TrackerUsersEditor";

// ---------------------------------------------------------------- readiness

const LABEL_FILTERS: { value: LabelFilter; label: string }[] = [
  { value: "missing", label: "Missing" },
  { value: "present", label: "Present" },
  { value: "all", label: "All" },
];

function isConflict(error: unknown): boolean {
  return error instanceof ApiError && error.status === 409;
}

function LabelsBody({ project }: { project: ProjectDetail }) {
  const labels = useProjectLabels(project.id);
  const [filter, setFilter] = useState<LabelFilter>("missing");

  const all = labels.data?.labels ?? [];
  const counts = labelCounts(all);
  const shown = filterLabels(all, filter);

  return (
    <div className="space-y-3">
      {labels.data && (
        <>
          <SegmentedControl
            label="Show labels"
            value={filter}
            onChange={setFilter}
            options={LABEL_FILTERS.map((option) => ({ ...option, count: counts[option.value] }))}
          />
          {shown.length === 0 ? (
            <p className={INTRO}>
              {filter === "missing"
                ? "The repository defines every label this project's processes use."
                : "No labels match this filter."}
            </p>
          ) : (
            <ul className="divide-y divide-default rounded-md border border-default">
              {shown.map((label) => (
                <li key={label.name} className="flex items-center gap-2 px-3 py-1.5 text-body">
                  {/* GitHub's own colour for the label, a fact about the repository rather than
                      a colour of this app's. */}
                  <span
                    aria-hidden
                    className="size-2.5 shrink-0 rounded-full"
                    style={{ backgroundColor: `#${label.color}` }}
                  />
                  <Code>{label.name}</Code>
                  <span className="min-w-0 flex-1 truncate text-body-sm text-subtle">
                    {label.description}
                  </span>
                  {label.exists === false && (
                    <Icon
                      glyph="status-warning"
                      label="Missing from the repository"
                      className="text-icon-warning"
                    />
                  )}
                  {label.exists === true && (
                    <Icon
                      glyph="status-success"
                      label="Defined in the repository"
                      className="text-icon-success"
                    />
                  )}
                </li>
              ))}
            </ul>
          )}
        </>
      )}
      {/* A 409 is the API's answer that no process is synced yet; any other failure is not, and
          says what it is. */}
      {isConflict(labels.error) ? (
        <EmptyState
          headingLevel={3}
          header="No process config yet"
          description="Sync a process to see the labels it uses."
        />
      ) : (
        <ErrorMessage
          error={labels.error}
          title="Couldn't load the labels"
          onRetry={() => labels.refetch()}
        />
      )}
    </div>
  );
}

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

/** The trackers a ticket source can name. Of the code hosts only the Git source's can be chosen:
 *  a run carries one host's credential, so tickets from the other host wait on a second one. A
 *  tracker that hosts no code holds its own connection, so it goes with either. A saved kind the
 *  list does not hold is still shown, so the Select never reads as some other tracker. */
function ticketTrackers(
  host: HostKind,
  installed: TrackerOut[],
  saved: string | null,
): { value: string; label: string; isDisabled: boolean }[] {
  const hosts = (["github", "gitlab"] as const).map((kind) => ({
    value: kind,
    label:
      kind === host
        ? `${HOST_NAMES[kind]} Issues`
        : `${HOST_NAMES[kind]} Issues (not with a ${HOST_NAMES[host]} Git source yet)`,
    isDisabled: kind !== host,
  }));
  const others = installed
    .filter((entry) => !entry.code_host)
    .map((entry) => ({ value: entry.kind, label: entry.name, isDisabled: false }));
  const options = [...hosts, ...others];
  return saved && !options.some((option) => option.value === saved)
    ? [...options, { value: saved, label: saved, isDisabled: false }]
    : options;
}

const isHostKind = (kind: string | null | undefined): kind is HostKind =>
  kind === "github" || kind === "gitlab";

/** Whether the Git source holds a connection a ticket source can use: GitHub's by its readiness
 *  row, GitLab's by its URL. A GitLab token may be the deployment's, which the page cannot see. */
function gitSourceConnected(project: ProjectDetail, host: HostKind): boolean {
  if (host === "github") {
    return !project.readiness.some(
      (row) => row.key === "github_connection" && row.state === "blocked",
    );
  }
  const bag = (project.settings?.gitlab ?? {}) as Record<string, unknown>;
  return String(bag.base_url ?? "").trim() !== "";
}

const placesOf = (project: ProjectDetail): Places => ({
  code: project.github_repo,
  issues: project.ticket_source?.external_ref ?? null,
});
const codePlace = (repo: string) => `code:${repo.toLowerCase()}`;
const issuesPlace = (repo: string | null | undefined) => `issues:${repo?.toLowerCase() ?? ""}`;

function githubModeOf(settings: Record<string, unknown> | undefined): GitHubMode | null {
  const mode = ((settings?.github ?? {}) as Record<string, unknown>).mode;
  return mode === "app" || mode === "token" || mode === "factorial" ? mode : null;
}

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

/** Where the project's tickets come from — the tracker, and the place in it — the tracker's own
 *  connection when it hosts no code, and the labels its tickets must carry, since a ticket's
 *  state shows on it through them. */
export function TicketSourceBody({
  project,
  rows,
  messagesSlot,
}: {
  project: ProjectDetail;
  rows: ReadinessItem[];
  /** Where the form's messages go: the top of the page. Undefined renders them in place. */
  messagesSlot?: HTMLElement | null;
}) {
  const labels = rows.find((row) => row.key === "labels");
  const people = rows.find((row) => row.key === "tracker_users");
  const installed = useTrackers().data ?? [];
  // The saved source's tracker: its connection route reads the tracker from the saved kind.
  const saved = project.ticket_source?.kind;
  const tracker = installed.find((entry) => entry.kind === saved && !entry.code_host);
  return (
    <div className="divide-y divide-default">
      <Subsection title={ROW_TITLES.ticket_source}>
        <TicketSourceForm project={project} installed={installed} messagesSlot={messagesSlot} />
      </Subsection>
      {tracker && (
        <Subsection title={ROW_TITLES.tracker} row={rows.find((row) => row.key === "tracker")}>
          <TrackerConnectionForm
            projectId={project.id}
            tracker={tracker}
            messagesSlot={messagesSlot}
          />
        </Subsection>
      )}
      {tracker && (
        <Subsection title={ROW_TITLES.tracker_users} row={people}>
          <TrackerUsersEditor projectId={project.id} tracker={tracker} row={people} />
        </Subsection>
      )}
      {labels && (
        <Subsection title={ROW_TITLES.labels} row={labels}>
          <LabelsBody project={project} />
        </Subsection>
      )}
    </div>
  );
}

/** The tracker and the place in it. A code host's tickets come through the Git source's
 *  connection, so for one this asks for none and waits for that connection before it saves
 *  anything. Any other tracker holds a connection of its own, set once the source is saved. */
function TicketSourceForm({
  project,
  installed,
  messagesSlot,
}: {
  project: ProjectDetail;
  installed: TrackerOut[];
  messagesSlot?: HTMLElement | null;
}) {
  const put = usePutTicketSource(project.id);
  const canManage = useCan("projects:manage");
  const forge = forgeHost(project.ticket_source, project.settings, project.forge);
  const host: HostKind = forge.kind === "gitlab" ? "gitlab" : "github";
  const gitlab = host === "gitlab";
  const name = HOST_NAMES[host];
  const connected = gitSourceConnected(project, host);
  const source = project.ticket_source;
  const savedKind = source?.kind ?? null;
  const [kind, setKind] = useState(savedKind && !isHostKind(savedKind) ? savedKind : host);
  const onTracker = !isHostKind(kind);
  const tracker = installed.find((entry) => entry.kind === kind);
  const trackerName = tracker?.name ?? kind;
  const mode = gitlab ? "gitlab" : githubModeOf(project.settings);
  // The Factorial GitHub App reads issues from the code repository a person proved, and no other.
  const factorial = mode === "factorial";
  const [typedIssues, setIssues] = useState(
    source && isHostKind(source.kind) ? source.external_ref : project.github_repo,
  );
  const issues = factorial ? project.github_repo : typedIssues;
  const issuesProblem = repoProblemOf(issues, host, forge.origin);
  const [typedRef, setRef] = useState(
    source && !isHostKind(source.kind) ? source.external_ref : "",
  );
  const ref = typedRef.trim();
  // No source yet counts as a change: the field starts on the project's repository, and saving
  // it as it stands is how most projects set one.
  const changed =
    kind !== savedKind ||
    (onTracker ? ref : repoName(issues, host, forge.origin)) !== (source?.external_ref ?? null);
  const noun = onTracker ? "tickets" : "issues";
  const polled = !source
    ? canManage
      ? "Not set yet: save to set it."
      : "Not set yet."
    : source.last_polled_at
      ? `Last checked for new ${noun} ${formatRelative(source.last_polled_at)}.`
      : `Not checked for new ${noun} yet.`;
  const gitSource = configurationHref(project.id, "repository-setup");
  const messages = (
    <>
      <ErrorMessage error={put.error} title="Couldn't save the ticket source" />
      {!onTracker && factorial && !connected && (
        <SectionMessage
          appearance="warning"
          title="Connect the Git source again"
          isAlert={put.isSuccess}
          actions={canManage ? [{ text: "Open Git source", to: gitSource }] : undefined}
        >
          The project reads no tickets and starts no runs until a person signs in to GitHub there
          and saves its repositories.
        </SectionMessage>
      )}
      {!onTracker && !factorial && !connected && (
        <SectionMessage
          appearance="warning"
          title="Set up the Git source first"
          actions={canManage ? [{ text: "Open Git source", to: gitSource }] : undefined}
        >
          Tickets come through the Git source's {name} connection, and this project has none yet.
        </SectionMessage>
      )}
    </>
  );
  const issuesField = (attempted: boolean) => (
    <TextField
      label={gitlab ? "GitLab project" : "Issues repository"}
      className={FIELD_WIDTH.repository}
      isRequired
      readOnly={!canManage || factorial}
      value={issues}
      onChange={(event) => setIssues(event.target.value)}
      placeholder={gitlab ? "https://gitlab.example.com/group/app" : `${forge.origin}/acme/widgets`}
      isMonospaced
      helperMessage={
        gitlab
          ? `Path with namespace. Issues and merge requests come from here. ${polled}`
          : factorial
            ? `The Factorial GitHub App reads issues from the project's repository. Change it on Git source. ${polled}`
            : `The repository whose issues become tickets. ${polled}`
      }
      errorMessage={
        (attempted || issues.trim() !== "") && issuesProblem ? issuesProblem : undefined
      }
    />
  );
  const refLabel = tracker?.ref_label ?? "Reference";
  const refField = (attempted: boolean) => (
    <TextField
      label={refLabel}
      className={FIELD_WIDTH.repository}
      isRequired
      readOnly={!canManage}
      value={typedRef}
      onChange={(event) => setRef(event.target.value)}
      placeholder={tracker?.ref_example}
      isMonospaced
      helperMessage={`Tickets come from here. ${polled}`}
      errorMessage={attempted && ref === "" ? `${refLabel} is required.` : undefined}
    />
  );
  return (
    <Form
      onSubmit={() => {
        if (!canManage) return;
        if (onTracker) put.mutate({ kind, external_ref: ref });
        else if (connected || factorial)
          put.mutate({
            kind: host,
            external_ref: repoName(issues, host, forge.origin),
            webhook_secret_ref: gitlab
              ? GITLAB_WEBHOOK_SECRET
              : (source?.webhook_secret_ref ?? null),
          });
      }}
      validate={() => (onTracker ? ref !== "" : !issuesProblem)}
      className="space-y-4"
    >
      {({ attempted }) => (
        <>
          {messagesSlot === undefined
            ? messages
            : messagesSlot && createPortal(messages, messagesSlot)}
          <Select
            label="Source"
            width="large"
            options={ticketTrackers(host, installed, savedKind)}
            value={kind}
            disabled={!canManage}
            onChange={(event) => {
              const chosen = event.target.value;
              setKind(chosen);
              setRef(source && chosen === source.kind ? source.external_ref : "");
            }}
            helperMessage={
              onTracker ? (
                kind === savedKind ? (
                  `Uses the ${trackerName} connection below.`
                ) : (
                  `Save, then connect ${trackerName} below.`
                )
              ) : (
                <>
                  Uses the {name} connection from the{" "}
                  <Link to={gitSource} className="underline underline-offset-2">
                    Git source
                  </Link>
                  .
                </>
              )
            }
          />
          {onTracker ? (
            refField(attempted)
          ) : canManage && connected && mode !== null && !factorial ? (
            <RepositoryPicker
              key={`${mode}:${project.id}`}
              label={gitlab ? "GitLab project" : "Issues repository"}
              request={{ kind: mode, project_id: project.id }}
              problem={null}
              value={repoName(issues, host, forge.origin)}
              onPick={setIssues}
              field={issuesField(attempted)}
            />
          ) : (
            issuesField(attempted)
          )}
          {canManage && (
            <FormFooter>
              <Button
                type="submit"
                appearance="primary"
                isDisabled={!changed || !(onTracker || connected || factorial)}
                isLoading={put.isPending}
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

/** One requirement of a page that holds several: its heading, its state on a line of its own
 *  under it, then its body. */
function Subsection({
  title,
  row,
  children,
}: {
  title: string;
  row?: ReadinessItem | null;
  children: ReactNode;
}) {
  return (
    <section className="space-y-3 p-4">
      <div className="space-y-1">
        <h3 className="text-heading-sm text-default">{title}</h3>
        {row && <RowState row={row} />}
      </div>
      {children}
    </section>
  );
}

/** A row's one-line state under its heading. A row nobody could check reads as information —
 *  "not checked: Factorial cannot reach …" is an explanation, not a defect — and says why when the
 *  server said, since "not checked" alone sends nobody anywhere. */
function RowState({ row }: { row: ReadinessItem }) {
  const readiness = readinessOf(row.key, row.state);
  const ink = row.state === "unknown" ? ROLE_ICON.information.ink : readiness.ink;
  const glyph = row.state === "unknown" ? ROLE_ICON.information.glyph : readiness.glyph;
  return (
    <p className="flex items-start gap-1.5 text-body-sm text-subtle">
      <Icon glyph={glyph} label={readiness.label} size="small" className={cx("mt-0.5", ink)} />
      <span className="min-w-0">
        <ServerText text={row.state === "unknown" && row.detail ? row.detail : row.summary} />
      </span>
    </p>
  );
}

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

/** The project's name and description. */
export function ProjectDetailsBody({ project }: { project: ProjectDetail }) {
  const update = useUpdateProject(project.id);
  const canManage = useCan("projects:manage");
  const [name, setName] = useState(project.name);
  const [description, setDescription] = useState(project.description ?? "");
  const nameProblem = name.trim() === "" ? "A project needs a name." : null;
  const changes = {
    ...(name.trim() !== project.name && { name: name.trim() }),
    // Empty clears it rather than storing "", so the list renders no subtitle at all.
    ...(description.trim() !== (project.description ?? "") && {
      description: description.trim() || null,
    }),
  };
  const changed = Object.keys(changes).length > 0;

  return (
    <Form
      onSubmit={() => canManage && update.mutate(changes)}
      validate={() => !nameProblem}
      className="space-y-4 p-4"
    >
      {({ attempted }) => (
        <>
          <div className={FIELD_WIDTH.name}>
            <TextField
              label="Name"
              isRequired
              readOnly={!canManage}
              value={name}
              onChange={(event) => setName(event.target.value)}
              errorMessage={attempted ? (nameProblem ?? undefined) : undefined}
            />
          </div>
          <div className={FIELD_WIDTH.prose}>
            <TextArea
              label="Description"
              readOnly={!canManage}
              value={description}
              onChange={(event) => setDescription(event.target.value)}
              placeholder={canManage ? "What this project builds, for whom" : undefined}
            />
          </div>
          {canManage && (
            <>
              <ErrorMessage error={update.error} title="Couldn't save the details" />
              <FormFooter>
                <Button
                  type="submit"
                  appearance="primary"
                  isDisabled={!changed}
                  isLoading={update.isPending}
                >
                  Save details
                </Button>
              </FormFooter>
            </>
          )}
        </>
      )}
    </Form>
  );
}
