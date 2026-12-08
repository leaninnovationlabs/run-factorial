import type { TrackerDisplay } from "../../api/types/projects";
import { type ForgeHost, forgeName, newTicketHref } from "../../forge";
import type { GalleryChoice } from "../process/ConfigGallery";
import { Code, cx, ErrorMessage, Icon, LinkButton, Lozenge, Panel, Spinner } from "../ui";
import {
  processStepTitle,
  SETUP_STEPS,
  type SetupProgress,
  type SetupStepState,
  templateName,
} from "./projectSetup";

const ENTRY_LABEL = "factorial:new";

/**
 * What Initialize project shows once it runs: one row per step, each with its own icon, and at
 * the end one message saying where the project stands. Only a failure says more than a word,
 * because it is the one thing the reader has to act on.
 *
 * A complete run ends on how to start the first ticket. Every template's entry asks for the
 * `factorial:new` label and an assignee, so that is what it says; a config copied from the
 * default branch has an entry of its own, so it says only to follow that, and names the default
 * process the copy was given.
 */
export function ProjectSetupView({
  projectId,
  repo,
  forge,
  tracker,
  progress,
  running,
  choice,
}: {
  projectId: number;
  repo: string;
  forge: ForgeHost;
  tracker: TrackerDisplay | null;
  progress: SetupProgress;
  running: boolean;
  choice: GalleryChoice;
}) {
  const failed = SETUP_STEPS.find((step) => progress[step.key].status === "failed");
  const failure = failed ? progress[failed.key] : undefined;
  const stopped = !running && failed !== undefined;
  const done = SETUP_STEPS.filter((step) => progress[step.key].status === "done").length;
  const settled = SETUP_STEPS.filter((step) => SETTLED.has(progress[step.key].status)).length;
  const processTitle = processStepTitle(choice);
  const projectHref = `/projects/${projectId}`;

  return (
    <div className="space-y-6">
      <Panel
        title="Setup"
        subtitle={`${done} of ${SETUP_STEPS.length} steps done`}
        actions={running ? <Spinner inline size="small" delay={0} label="Working" /> : undefined}
      >
        <div
          role="progressbar"
          aria-label="Setup progress"
          aria-valuemin={0}
          aria-valuemax={SETUP_STEPS.length}
          aria-valuenow={settled}
          className="h-1 w-full bg-neutral"
        >
          <div
            className={cx(
              "h-full transition-[width] duration-500 ease-out motion-reduce:transition-none",
              failed ? "bg-danger-bold" : "bg-neutral-bold",
            )}
            style={{ width: `${(settled / SETUP_STEPS.length) * 100}%` }}
          />
        </div>
        <ol className="divide-y divide-default" aria-label="Setup steps">
          {SETUP_STEPS.map((step) => {
            const state = progress[step.key];
            return (
              <li
                key={step.key}
                className="flex items-center gap-4 px-4 py-3"
                data-step={step.key}
                data-status={state.status}
              >
                <span
                  className={cx(
                    "inline-flex size-9 shrink-0 items-center justify-center rounded-md",
                    TILE[state.status],
                  )}
                >
                  <Icon glyph={step.glyph} />
                </span>
                <div className="min-w-0 flex-1">
                  <p
                    className={cx(
                      "text-body font-medium",
                      state.status === "pending" ? "text-subtle" : "text-default",
                    )}
                  >
                    {step.key === "process" ? processTitle : step.title}
                  </p>
                  <p className="text-body-sm text-subtlest">{step.description}</p>
                </div>
                <Status state={state} stopped={stopped} />
              </li>
            );
          })}
        </ol>
      </Panel>

      {running ? (
        <p className="text-body-sm text-subtle">
          This takes a minute. Keep this page open until it finishes.
        </p>
      ) : failed && failure && "error" in failure ? (
        <div className="space-y-4">
          <ErrorMessage error={failure.error} title={failed.failure} />
          <div className="flex flex-wrap items-center justify-between gap-3">
            <p className="text-body-sm text-subtle">
              Finish the steps that did not run on the project's Settings page.
            </p>
            <LinkButton to={projectHref} appearance="primary">
              Open the project
            </LinkButton>
          </div>
        </div>
      ) : (
        <GetStarted
          projectId={projectId}
          repo={repo}
          forge={forge}
          tracker={tracker}
          choice={choice}
        />
      )}
    </div>
  );
}

const SETTLED = new Set<SetupStepState["status"]>(["done", "failed"]);

/** The tile behind a step's icon says its status; the lozenge beside it says it in words. */
const TILE: Record<SetupStepState["status"], string> = {
  pending: "bg-neutral text-icon-subtlest",
  running: "bg-neutral text-icon",
  done: "bg-neutral-bold text-icon-inverse",
  failed: "bg-danger text-icon-danger",
};

function Status({ state, stopped }: { state: SetupStepState; stopped: boolean }) {
  switch (state.status) {
    case "running":
      return <Spinner inline size="small" delay={0} label="Running" />;
    case "done":
      return <Lozenge isBold>Done</Lozenge>;
    case "failed":
      return <Lozenge appearance="danger">Failed</Lozenge>;
    case "pending":
      return stopped ? <Lozenge isQuiet>Not run</Lozenge> : null;
  }
}

function GetStarted({
  projectId,
  repo,
  forge,
  tracker,
  choice,
}: {
  projectId: number;
  repo: string;
  forge: ForgeHost;
  tracker: TrackerDisplay | null;
  choice: GalleryChoice;
}) {
  const template = templateName(choice.title);
  // GitHub's new-issue form takes its labels from the address; GitLab's does not by name.
  const newTicket = newTicketHref(tracker);
  const newIssue =
    newTicket &&
    newTicket + (tracker?.kind === "github" ? `?labels=${encodeURIComponent(ENTRY_LABEL)}` : "");
  const steps = [
    {
      title: `Open an issue in ${repo}`,
      body: "Describe the change you want, as you would for a teammate. The issue is the brief.",
    },
    {
      title: "Label it and assign it",
      body: (
        <>
          Add the <Code>{ENTRY_LABEL}</Code> label and assign it to yourself. That is what lets
          Factorial pick it up.
        </>
      ),
    },
    {
      title: "Review as it goes",
      body: "Agents do the work step by step, and you approve at each review gate. Every run shows on the project's Tickets page.",
    },
  ];

  return (
    <Panel>
      <div className="space-y-6 p-6">
        <div className="flex items-start gap-4">
          <span className="inline-flex size-10 shrink-0 items-center justify-center rounded-full bg-neutral-bold text-icon-inverse">
            <Icon glyph="sparkles" />
          </span>
          <div className="space-y-1">
            <h2 className="text-heading-md text-default">You're all set</h2>
            <p className="text-body text-subtle">
              The project is active and runs the {template} process. Start your first ticket in
              three steps.
            </p>
          </div>
        </div>

        <ol className="grid gap-4 md:grid-cols-3">
          {steps.map((step, index) => (
            <li key={step.title} className="space-y-2 rounded-md bg-surface-sunken p-4">
              <span className="inline-flex size-6 items-center justify-center rounded-full bg-neutral-bold text-body-sm font-medium text-inverse">
                {index + 1}
              </span>
              <p className="text-body font-medium text-default">{step.title}</p>
              <p className="text-body-sm text-subtle">{step.body}</p>
            </li>
          ))}
        </ol>

        <div className="flex flex-wrap items-center justify-between gap-3 border-t border-default pt-4">
          <p className="text-body-sm text-subtle">
            Before you rely on it, protect your default branch so a merge needs an approval. The
            project's Settings page shows how.
          </p>
          <div className="flex flex-wrap gap-2">
            {newIssue && (
              <LinkButton href={newIssue}>
                Open {tracker?.ticket_noun === "issue" ? "an issue" : `a ${tracker?.ticket_noun}`}{" "}
                on {tracker?.name ?? forgeName(forge)}
              </LinkButton>
            )}
            <LinkButton to={`/projects/${projectId}/tickets`} appearance="primary">
              Go to the project
            </LinkButton>
          </div>
        </div>
      </div>
    </Panel>
  );
}
