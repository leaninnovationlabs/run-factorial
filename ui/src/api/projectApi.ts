import { orgPath, request, send } from "./http";
import type {
  GitHubApp,
  GitHubConnection,
  GitHubConnectionIn,
  GitHubPermission,
  RepositorySearch,
  RepositorySearchIn,
} from "./types/config";
import type {
  Project,
  ProjectDetail,
  ProjectListItem,
  ProjectPatched,
  ProjectReadiness,
  ProjectsUsage,
  SecretDelivery,
  SecretDeliveryWrite,
  SecretWrite,
  TicketSource,
} from "./types/projects";
import type {
  PermitsChange,
  ProjectIn,
  ProjectPatch,
  TicketSourceIn,
  TrackerConnectionIn,
  TrackerConnectionOut,
  TrackerOut,
  TrackerPersonOut,
  TrackerUsersChange,
  TrackerUsersOut,
} from "./types/requests";

export const projectApi = {
  listProjects: () => request<ProjectListItem[]>(orgPath("/projects")),
  getProjectsUsage: () => request<ProjectsUsage>(orgPath("/projects/usage")),

  getProject: (id: number) => request<ProjectDetail>(`/api/projects/${id}`),

  /** The repo-side readiness rows, off the project page's critical path. */
  getProjectReadiness: (id: number) => request<ProjectReadiness>(`/api/projects/${id}/readiness`),

  createProject: (body: ProjectIn) => send<Project>("POST", orgPath("/projects"), body),

  updateProject: (id: number, body: ProjectPatch) =>
    send<ProjectPatched>("PATCH", `/api/projects/${id}`, body),

  changePermits: (id: number, body: PermitsChange) =>
    send<Project>("PATCH", `/api/projects/${id}/permits`, body),

  setProjectActive: (id: number, active: boolean) =>
    send<Project>("PUT", `/api/projects/${id}/active`, { active }),

  putTicketSource: (id: number, body: TicketSourceIn) =>
    send<TicketSource>("PUT", `/api/projects/${id}/ticket-source`, {
      kind: body.kind ?? "github",
      ...body,
    }),

  listTrackers: () => request<TrackerOut[]>("/api/trackers"),

  getTrackerConnection: (id: number) =>
    request<TrackerConnectionOut>(`/api/projects/${id}/tracker-connection`),

  putTrackerConnection: (id: number, body: TrackerConnectionIn) =>
    send<TrackerConnectionOut>("PUT", `/api/projects/${id}/tracker-connection`, body),

  getTrackerUsers: (id: number) => request<TrackerUsersOut>(`/api/projects/${id}/tracker-users`),

  searchTrackerPeople: (id: number, query: string) =>
    request<TrackerPersonOut[]>(
      `/api/projects/${id}/tracker-users/search?${new URLSearchParams({ q: query })}`,
    ),

  patchTrackerUsers: (id: number, body: TrackerUsersChange) =>
    send<Project>("PATCH", `/api/projects/${id}/tracker-users`, body),

  listGitHubPermissions: () => request<GitHubPermission[]>("/api/github-permissions"),

  getGitHubConnection: (id: number) =>
    request<GitHubConnection>(`/api/projects/${id}/github-connection`),

  putGitHubConnection: (id: number, body: GitHubConnectionIn) =>
    send<GitHubConnection>("PUT", `/api/projects/${id}/github-connection`, body),

  getGitHubApp: () => request<GitHubApp>(orgPath("/github-app")),

  searchRepositories: (body: RepositorySearchIn) =>
    send<RepositorySearch>("POST", orgPath("/repositories/search"), body),

  putSecret: (id: number, name: string, body: SecretWrite) =>
    send<{ name: string }>("PUT", `/api/projects/${id}/secrets/${encodeURIComponent(name)}`, body),

  patchSecretDelivery: (id: number, name: string, body: SecretDeliveryWrite) =>
    send<SecretDelivery>("PATCH", `/api/projects/${id}/secrets/${encodeURIComponent(name)}`, body),

  deleteSecret: (id: number, name: string) =>
    send<void>("DELETE", `/api/projects/${id}/secrets/${encodeURIComponent(name)}`),

  createLabels: (id: number) => send<{ created: string[] }>("POST", `/api/projects/${id}/labels`),
};
