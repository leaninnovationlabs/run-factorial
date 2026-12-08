import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { useLocation, useNavigate } from "react-router-dom";
import { api } from "../api/client";
import { ApiError } from "../api/http";
import { keys } from "../api/queries";
import {
  GITLAB_WEBHOOK_SECRET,
  GitSourceFields,
  issuesElsewhere,
  REPOSITORY_STORED,
  type Repositories,
  RepositoriesMoved,
  useGitSource,
} from "../components/configuration/GitSourceFields";
import { leaveForGitHub, useGitHubReturn } from "../components/configuration/githubReturn";
import { FIELD_WIDTH } from "../components/configuration/RowMessage";
import { RuntimeFirstMessage, useRuntimeReadiness } from "../components/runtimes/RuntimeFirst";
import {
  Button,
  ErrorMessage,
  Form,
  FormFooter,
  LinkButton,
  PageHeader,
  Panel,
  RequiredLegend,
  TextField,
  usePageTitle,
} from "../components/ui";
import { useOrg } from "../org";

/**
 * Step one of configuring a project: name it, and set up its Git source — the host, the
 * repository and the connection — with the same fields the Git source page draws, since every
 * other page reads through that connection.
 *
 * The ticket source comes with it: the same host's issues, on the project's repository, the one
 * source a project may have until a run can carry a second host's credential. The Tickets page
 * still changes it. Once the connection holds, the page opens Initialize project, which offers
 * the rest — the branch, a process template, its runtime, the labels and activation — or lets the
 * person skip to the project's own pages.
 *
 * With the Factorial GitHub App, the sign-in to GitHub comes before the project exists, and what
 * the form holds waits for the return.
 *
 * The project is created first, then its ticket source, then its connection. A step that fails
 * leaves the project made and nothing locked: the next press saves the whole form onto that
 * project, then repeats every step after the create, each of them a replace.
 */
export function NewProjectPage() {
  const navigate = useNavigate();
  const client = useQueryClient();
  const org = useOrg();
  const { pathname } = useLocation();
  const returned = useGitHubReturn();
  const kept = returned.draft;
  const [name, setName] = useState(kept?.name ?? "");
  const [description, setDescription] = useState(kept?.description ?? "");
  const [repo, setRepo] = useState(kept?.repo ?? "");
  const [created, setCreated] = useState<number | null>(kept?.created ?? null);
  const [moved, setMoved] = useState<Repositories | null>(null);
  const [partial, setPartial] = useState(false);
  const source = useGitSource({
    projectId: 0,
    initialHost: "github",
    repo,
    settings: undefined,
    secretNames: [],
    returned,
    requireConnection: true,
  });
  const setup = useMutation({
    mutationFn: async () => {
      setMoved(null);
      setPartial(false);
      let id = created;
      if (id === null) {
        id = (
          await api.createProject({
            name: name.trim(),
            github_repo: source.repoPath,
            description: description.trim() || null,
            settings: source.settingsFor(),
          })
        ).id;
        setCreated(id);
      } else {
        // An empty description clears it: the PATCH reads null as "leave it alone".
        await api.updateProject(id, {
          name: name.trim(),
          description: description.trim(),
          github_repo: source.repoPath,
          settings: source.settingsFor(),
        });
      }
      const connection = source.connection();
      try {
        await api.putTicketSource(id, {
          kind: source.host,
          external_ref: source.issuesPath,
          webhook_secret_ref: source.gitlab ? GITLAB_WEBHOOK_SECRET : null,
        });
        if (connection) {
          try {
            await api.putGitHubConnection(id, connection);
          } catch (error) {
            if (source.factorial) await showProject(id, error);
            throw error;
          }
        }
      } catch (error) {
        setPartial(source.factorial);
        throw error;
      }
      for (const [secret, value] of source.secrets()) {
        await api.putSecret(id, secret, { value });
      }
      return id;
    },
    onSettled: () => client.invalidateQueries({ queryKey: keys.projects, exact: true }),
  });
  /** A conflict: another member moved the project's repositories. */
  const showProject = async (id: number, error: unknown) => {
    client.invalidateQueries({ queryKey: keys.githubApp });
    if (!(error instanceof ApiError) || error.status !== 409) return;
    const now = await api.getProject(id).catch(() => null);
    if (!now) return;
    const found = { repo: now.github_repo, issues: issuesElsewhere(now) };
    setMoved(source.drawnAs(found) ? null : found);
  };
  usePageTitle(["Create project"]);
  const readiness = useRuntimeReadiness();

  const nameProblem = name.trim() === "" ? "Give the project a name." : null;

  if (readiness !== "ready") {
    return (
      <div className="space-y-6">
        <PageHeader title="Create project" />
        <RuntimeFirstMessage readiness={readiness} />
      </div>
    );
  }

  // The call's own onSuccess, not the hook's: it does not run once the page is gone, so a person
  // who moved on is not pulled back when the setup finishes.
  const submit = () =>
    setup.mutate(undefined, { onSuccess: (id) => navigate(`/projects/${id}/initialize`) });

  return (
    <div className="space-y-6">
      <PageHeader title="Create project" />

      <Panel>
        <Form validate={() => source.check() && !nameProblem} onSubmit={submit}>
          {({ attempted }) => (
            <div className="divide-y divide-default">
              <section className="space-y-3 p-4">
                <h3 className="text-heading-sm text-default">Details</h3>
                <RequiredLegend />
                <TextField
                  label="Name"
                  className={FIELD_WIDTH.name}
                  isRequired
                  value={name}
                  autoFocus={returned.draft === null}
                  onChange={(event) => setName(event.target.value)}
                  placeholder="widgets"
                  helperMessage="Must be unique in this organization."
                  errorMessage={attempted ? (nameProblem ?? undefined) : undefined}
                />
                <TextField
                  label="Description"
                  className={FIELD_WIDTH.prose}
                  value={description}
                  onChange={(event) => setDescription(event.target.value)}
                  placeholder="What this project builds, for whom"
                />
              </section>

              <section className="space-y-4 p-4">
                <h3 className="text-heading-sm text-default">Git source</h3>
                <GitSourceFields
                  source={source}
                  repo={repo}
                  onRepo={setRepo}
                  canManage
                  cards
                  attempted={attempted}
                  onSignIn={(install) =>
                    leaveForGitHub(
                      org,
                      pathname,
                      {
                        name,
                        description,
                        created,
                        repo: source.repoPath,
                        places: null,
                      },
                      install,
                    )
                  }
                />
              </section>

              <div className="space-y-4 p-4">
                <RepositoriesMoved at={moved} />
                {created === null ? (
                  <ErrorMessage error={setup.error} title="Couldn't create the project" />
                ) : (
                  <ErrorMessage
                    error={setup.error}
                    title="The project is created, but its setup is not finished"
                  >
                    {partial && `${REPOSITORY_STORED} `}Fix what it says and press Finish setup.
                  </ErrorMessage>
                )}
                <FormFooter align="end">
                  {created === null ? (
                    <LinkButton to="/projects">Cancel</LinkButton>
                  ) : (
                    <LinkButton to={`/projects/${created}`}>Open the project</LinkButton>
                  )}
                  <Button type="submit" appearance="primary" isLoading={setup.isPending}>
                    {created === null ? "Create project" : "Finish setup"}
                  </Button>
                </FormFooter>
              </div>
            </div>
          )}
        </Form>
      </Panel>
    </div>
  );
}
