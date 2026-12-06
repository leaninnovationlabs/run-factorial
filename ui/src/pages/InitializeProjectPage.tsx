import { useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { useNavigate } from "react-router-dom";
import { keys } from "../api/keys";
import { useProjectReadiness } from "../api/queries";
import { ProjectSetupView } from "../components/configuration/ProjectSetupView";
import {
  initialProgress,
  runProjectSetup,
  SETUP_STEPS,
  type SetupProgress,
  type SetupStepKey,
  type SetupStepState,
} from "../components/configuration/projectSetup";
import { branchState } from "../components/configuration/readiness";
import { ConfigGallery, type GalleryChoice } from "../components/process/ConfigGallery";
import {
  configurationHref,
  ProjectPageState,
  projectHref,
  useProjectRoute,
} from "../components/project";
import { Icon, PageHeader, Panel, SectionMessage, Spinner, usePageTitle } from "../components/ui";
import { forgeHost, trackerHost } from "../forge";
import { usePersistentState } from "../storage";

/** The template picked when the page opens: the smallest one, which suits a first project. */
const FIRST_PICK = "template:simple";

/**
 * Initialize project: what Create project opens once the connection holds, and what the project's
 * dashboard points at while the project has no process. It says what initializing does, offers
 * the Process page's own template gallery — the same cards and preview, so a template reads the
 * same in both places — and runs the steps (`projectSetup.ts`) once the person presses
 * Initialize project. Skip leaves every step to the project's own pages.
 *
 * A project whose `factorial` branch readiness reports is not offered the gallery: that branch's
 * head is the person's to review on the Process page, and nothing here may replace it. Without a
 * process yet, the page says initializing is not finished and sends the person there. When
 * readiness could not check the branch, the server's refusal of an existing one stops the run.
 */
export function InitializeProjectPage() {
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const { projectId, query, project } = useProjectRoute();
  const readiness = useProjectReadiness(projectId, { enabled: project !== undefined });
  const [choice, setChoice] = useState<GalleryChoice | null>(null);
  const [progress, setProgress] = useState<SetupProgress>(initialProgress);
  const [running, setRunning] = useState(false);
  // The gallery's buttons and runtime sit in the header, the first thing the page shows, rather
  // than under an overview a reader has to pass to reach them.
  const [actionsSlot, setActionsSlot] = useState<HTMLElement | null>(null);
  usePageTitle(["Initialize", project?.name, "Projects"]);

  if (!project) return <ProjectPageState projectId={projectId} query={query} />;

  const report = (key: SetupStepKey, state: SetupStepState) =>
    setProgress((current) => ({ ...current, [key]: state }));

  const start = async (picked: GalleryChoice) => {
    setChoice(picked);
    setRunning(true);
    await runProjectSetup(project.id, picked, report);
    setRunning(false);
    // The list's key prefixes every project's, so this one call refreshes this project too.
    void queryClient.invalidateQueries({ queryKey: keys.projects });
  };

  const forge = forgeHost(project.ticket_source, project.settings, project.forge);
  const tracker = trackerHost(project);

  if (choice !== null) {
    const complete = SETUP_STEPS.every((step) => progress[step.key].status === "done");
    return (
      <div className="space-y-6">
        <PageHeader title={complete ? project.name : `Initializing ${project.name}`} />
        <ProjectSetupView
          projectId={project.id}
          repo={project.github_repo}
          forge={forge}
          tracker={tracker}
          progress={progress}
          running={running}
          choice={choice}
        />
      </div>
    );
  }

  const branch = branchState(readiness.data?.readiness.find((row) => row.key === "config_branch"));
  const branchExists = branch === "ok" || branch === "unknown-head";

  return (
    <div className="space-y-6">
      <PageHeader
        title="Initialize project"
        actions={<span ref={setActionsSlot} className="flex flex-wrap items-center gap-2" />}
      />

      {readiness.isPending ? (
        <Spinner label="Reading the repository…" />
      ) : project.processes.length > 0 ? (
        <SectionMessage
          appearance="information"
          title={`${project.name} is already initialized`}
          actions={[
            { text: "Review its process", to: configurationHref(project.id, "process") },
            { text: "Open the project", to: projectHref(project.id) },
          ]}
        >
          It has a process already. Change it, or add another, on its Settings page.
        </SectionMessage>
      ) : branchExists ? (
        <SectionMessage
          appearance="warning"
          title="Initializing isn't finished"
          actions={[
            { text: "Open Process settings", to: configurationHref(project.id, "process") },
            { text: "Open the project", to: projectHref(project.id) },
          ]}
        >
          {branch === "unknown-head"
            ? "Its repository already has a factorial branch. Review that branch's config on the Settings page, under Process, before the project uses it."
            : "Its factorial branch exists, but no process is synced from it yet. On the Settings page, under Process, press Edit config to write one, then Commit and sync."}
        </SectionMessage>
      ) : (
        <>
          <Overview name={project.name} />
          <Panel>
            <ConfigGallery
              project={project}
              mode="branch-missing"
              busy={false}
              error={null}
              onImport={(picked) => void start(picked)}
              onCancel={() => navigate(projectHref(project.id))}
              actionsSlot={actionsSlot}
              initialPick={FIRST_PICK}
              setup
              copy={{
                title: "Choose a template",
                intro:
                  "Each template is a process a ticket goes through, with the agents that do its steps. Pick one to preview it, and the runtime its agents run on.",
                action: "Initialize project",
                cancel: "Skip for now",
              }}
            />
          </Panel>
        </>
      )}
    </div>
  );
}

const OVERVIEW_KEY = "factorial.initialize.overview";
const parseOpen = (stored: string | null) => stored !== "closed";
const serializeOpen = (open: boolean) => (open ? "open" : "closed");

/** What initializing does, as the same steps the progress then shows. It folds away for someone
 *  who has read it once, and stays folded on the next project they initialize. */
function Overview({ name }: { name: string }) {
  const [open, setOpen] = usePersistentState(OVERVIEW_KEY, parseOpen, serializeOpen);
  return (
    <Panel
      title={`Get ${name} ready for its first ticket`}
      isCollapsible
      isOpen={open}
      onToggle={() => setOpen((previous) => !previous)}
    >
      <div className="space-y-5 p-4">
        <div className="space-y-1">
          <p className="max-w-3xl text-body text-subtle">
            Initializing sets up everything Factorial needs to work on this repository's issues.
            Pick a template below and press Initialize project. Factorial then does each of these
            steps for you, and you can watch them run.
          </p>
        </div>
        <ol className="grid gap-3 sm:grid-cols-2 lg:grid-cols-5">
          {SETUP_STEPS.map((step, index) => (
            <li key={step.key} className="flex gap-3 rounded-md bg-surface-sunken p-3">
              <span className="inline-flex size-8 shrink-0 items-center justify-center rounded-md bg-neutral text-icon">
                <Icon glyph={step.glyph} />
              </span>
              <div className="min-w-0 space-y-0.5">
                <p className="text-body-sm font-medium text-default">
                  {index + 1}. {step.title}
                </p>
                <p className="text-body-sm text-subtle">{step.description}</p>
              </div>
            </li>
          ))}
        </ol>
        <p className="text-body-sm text-subtle">
          Nothing the repository already has is replaced. Branch protection stays yours to set up,
          because Factorial is never allowed to change it.
        </p>
      </div>
    </Panel>
  );
}
