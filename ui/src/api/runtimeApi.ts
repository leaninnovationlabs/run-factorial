import { orgPath, request, send } from "./http";
import type { ManagedRuntimeState } from "./types/assistant";
import type {
  CredentialTest,
  Runtime,
  RuntimeCheckIn,
  RuntimeCheckOut,
  RuntimeIn,
  RuntimeLogin,
  RuntimeLoginStatus,
  RuntimeOptions,
  RuntimePatch,
  RuntimeProject,
  RuntimeTemplateBuild,
} from "./types/runtimes";

export const runtimeApi = {
  // --- runtimes: operator-owned, referenced by slug from a repo's process.yaml -------------------

  listRuntimes: () => request<Runtime[]>(orgPath("/runtimes")),

  createRuntime: (body: RuntimeIn) => send<Runtime>("POST", orgPath("/runtimes"), body),

  /** Whether the deployment offers the Factorial Managed runtime, and whether this org has it. */
  managedRuntime: () => request<ManagedRuntimeState>(orgPath("/runtimes/managed")),

  /** Re-adds the Factorial Managed runtime. 409 with a plain sentence when it is present or not
   *  offered. Never `createRuntime` for this: that POST would clear the org's removed flag. */
  addManagedRuntime: () => send<Runtime>("POST", orgPath("/runtimes/managed")),

  /** Tests the keys a create would store; nothing is stored. */
  checkRuntime: (body: RuntimeCheckIn) =>
    send<RuntimeCheckOut>("POST", orgPath("/runtimes/check"), body),

  /** Deployment-wide, so no org in the path. */
  runtimeOptions: () => request<RuntimeOptions>("/api/runtime-options"),

  /** Name and details only: slug and type are immutable, and the server answers 422 to either. */
  updateRuntime: (id: number, body: RuntimePatch) =>
    send<Runtime>("PATCH", `/api/runtimes/${id}`, body),

  /** 409 while a running, waiting or interrupted step_run still references it — the reason is
   *  in `detail`, and the page shows it as-is. */
  deleteRuntime: (id: number) => send<void>("DELETE", `/api/runtimes/${id}`),

  /** The projects whose latest process version names this runtime — the rows its
   *  `connected_projects` counts. */
  listRuntimeProjects: (id: number) => request<RuntimeProject[]>(`/api/runtimes/${id}/projects`),
  listRuntimeTemplates: (id: number) =>
    request<RuntimeTemplateBuild[]>(`/api/runtimes/${id}/templates`),

  /** Write-only, like a project secret: the value goes in and only the name comes back. */
  putRuntimeCredential: (id: number, name: string, value: string) =>
    send<{ name: string }>("PUT", `/api/runtimes/${id}/credentials/${encodeURIComponent(name)}`, {
      value,
    }),

  deleteRuntimeCredential: (id: number, name: string) =>
    send<void>("DELETE", `/api/runtimes/${id}/credentials/${encodeURIComponent(name)}`),

  /** The vendor's cheapest authenticated call with the stored credential; nothing is stored. */
  testRuntimeCredential: (id: number) =>
    send<CredentialTest>("POST", `/api/runtimes/${id}/test-credential`),

  /** Start `codex login --device-auth` on the host. 202 with the URL and the one-time code;
   *  409 for an api-key type, and for a claude subscription (no device flow: the token from
   *  `claude setup-token` is pasted instead). */
  startRuntimeLogin: (id: number) => send<RuntimeLogin>("POST", `/api/runtimes/${id}/login`),

  /** The session lives in the API process's memory, so it is polled at the API that started
   *  it — a restart between the two calls answers 404, which the page reads as "start again". */
  getRuntimeLoginStatus: (id: number, sessionId: string) =>
    request<RuntimeLoginStatus>(`/api/runtimes/${id}/login/${encodeURIComponent(sessionId)}`),
};
