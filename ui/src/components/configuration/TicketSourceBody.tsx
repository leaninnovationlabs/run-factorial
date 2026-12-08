import { useState } from "react";
import { createPortal } from "react-dom";
import { Link } from "react-router-dom";
import { useCan } from "../../api/organizationQueries";
import { usePutTicketSource, useTrackers } from "../../api/queries";
import type { GitHubMode, ReadinessItem } from "../../api/types/config";
import type { ProjectDetail } from "../../api/types/projects";
import type { TrackerOut } from "../../api/types/requests";
import { forgeHost } from "../../forge";
import { formatRelative } from "../../format";
import { configurationHref } from "../project/place";
import { Button, ErrorMessage, Form, FormFooter, SectionMessage, Select, TextField } from "../ui";
import {
  GITLAB_WEBHOOK_SECRET,
  HOST_NAMES,
  type HostKind,
  repoName,
  repoProblemOf,
} from "./GitSourceFields";
import { gitSourceConnected, isHostKind } from "./gitSource";
import { LabelsBody } from "./LabelsBody";
import { RepositoryPicker } from "./RepositoryList";
import { FIELD_WIDTH } from "./RowMessage";
import { ROW_TITLES } from "./readiness";
import { Subsection } from "./Subsection";
import { TrackerConnectionForm } from "./TrackerConnectionForm";
import { TrackerUsersEditor } from "./TrackerUsersEditor";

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

function githubModeOf(settings: Record<string, unknown> | undefined): GitHubMode | null {
  const mode = ((settings?.github ?? {}) as Record<string, unknown>).mode;
  return mode === "app" || mode === "token" || mode === "factorial" ? mode : null;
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
