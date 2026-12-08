import { request, send } from "./http";
import type {
  ConfigBranchResult,
  ConfigCommitResult,
  ConfigDelete,
  ConfigEdit,
  ConfigPreview,
  DraftCheck,
  RestorePreview,
  SelectedFile,
} from "./types/config";
import type {
  ConfigAdoption,
  PendingIssue,
  ProcessSync,
  ProcessVersion,
  Project,
  UnknownHead,
} from "./types/projects";
import type {
  AgentDetail,
  ConfigFileContent,
  ConfigFiles,
  LabelSpec,
  ProcessTemplate,
  ProcessValidateResult,
  ProcessVersionRaw,
} from "./types/requests";

export const configApi = {
  /** Create the `factorial` branch, empty but for a README. */
  createConfigBranch: (id: number) =>
    send<ConfigBranchResult>("POST", `/api/projects/${id}/config-branch`),

  /** The commits and files a direct push added to `factorial` since the last known commit. */
  getUnknownHead: (id: number) =>
    request<UnknownHead>(`/api/projects/${id}/config-branch/unknown-head`),

  /** Vouch for the head the person reviewed, by its full sha, then sync it. */
  adoptConfigHead: (id: number, sha: string) =>
    send<ConfigAdoption>("POST", `/api/projects/${id}/config-branch/adoptions`, { sha }),

  /** Snapshot every lane the repo offers, at one sha (design.md §2.8). `ref` null = the repo's
   *  `factorial` branch. One outcome per lane comes back — see `ProcessSyncResult`. */
  syncProcessVersions: (id: number, ref: string | null) =>
    send<ProcessSync>("POST", `/api/projects/${id}/process-versions/sync`, { ref }),

  /** Choose the lane an issue with no `factorial:process:` label enters. `null` clears it, which
   *  is allowed and then requires every issue to carry a label. A settings write, never a repo
   *  edit: the default is operator state Postgres owns (design.md §7.5). */
  setDefaultProcess: (id: number, processKey: string | null) =>
    send<Project>("PUT", `/api/projects/${id}/default-process`, { process_key: processKey }),

  /** Every open issue the admission pass declines, and why — recomputed, never read back from
   *  the event log. */
  listPendingIssues: (id: number) => request<PendingIssue[]>(`/api/projects/${id}/pending`),

  /** What a commit from this draft would create under `.factorial/`. Reads the repo; writes
   *  nothing. The file explorer's tree is built from the result. */
  previewConfigBundle: (id: number, content: string) =>
    send<ConfigPreview>("POST", `/api/projects/${id}/config-preview`, { content }),

  /** The App commits the process file, plus every file the operator assembled, straight onto
   *  `factorial`, then syncs exactly that commit (design.md §7.7). 409 when the branch is
   *  missing, its head is unknown, it moved while committing, or GitHub refused the commit; 503
   *  when the project has no GitHub connection — the copy/download path stays the fallback. A sync that fails after the commit landed still answers 201, with
   *  `sync_error` set.
   *
   *  `content` is committed byte for byte, so hand edits survive. `files` may name only paths
   *  the server's own freshly-recomputed proposal for `content` still contains — it refuses
   *  anything else, the process file included — that always comes from `content`. `edits` rewrite
   *  files the branch already has, each from the blob it started from; 409 when that blob moved,
   *  422 for a path that is not a file under the config folder on the branch, one sent twice, or
   *  the lane's own process file. `created` are new files: 422 for a path outside the config
   *  folder, with an unsafe name, or with anything on the branch at, above or inside it.
   *  `deleted` are files the branch has, each at the blob it was listed at: 409 when that blob
   *  moved, 422 for a path outside the config folder, one also written by this commit, or the
   *  last process. One the branch no longer has is skipped. */
  commitConfig: (
    id: number,
    content: string,
    files: SelectedFile[],
    edits: ConfigEdit[],
    created: SelectedFile[] = [],
    deleted: ConfigDelete[] = [],
    expectedHead?: string,
  ) =>
    send<ConfigCommitResult>("POST", `/api/projects/${id}/config-commits`, {
      content,
      files,
      edits,
      created,
      deleted,
      ...(expectedHead ? { expected_head: expectedHead } : {}),
    }),

  /** Every snapshot of every process, the current one first within each process. */
  listProcessVersions: (id: number) =>
    request<ProcessVersion[]>(`/api/projects/${id}/process-versions`),

  /** What restoring the config folder to this version would write, delete and retire. Writes
   *  nothing. 409 while the branch head is one no one vouches for. */
  getRestorePreview: (id: number, versionId: number) =>
    request<RestorePreview>(`/api/projects/${id}/process-versions/${versionId}/restore`),

  /** Commits the config folder back to a synced version's, as a new commit on `factorial`, and
   *  syncs it. 409 when the head is no longer `expectedHead`, the one the preview read. */
  restoreConfig: (id: number, versionId: number, expectedHead: string) =>
    send<ConfigCommitResult>("POST", `/api/projects/${id}/config-restores`, {
      version_id: versionId,
      expected_head: expectedHead,
    }),

  /** `commitConfig`'s own checks on the same draft, as a verdict. Writes nothing. A draft that
   *  could be judged answers 200 either way; a forge that cannot be read is still an error. */
  checkConfig: (
    id: number,
    content: string,
    files: SelectedFile[],
    edits: ConfigEdit[],
    created: SelectedFile[] = [],
    deleted: ConfigDelete[] = [],
  ) =>
    send<DraftCheck>("POST", `/api/projects/${id}/config-checks`, {
      content,
      files,
      edits,
      created,
      deleted,
    }),

  /** One version WITH its stored parse — what a snapshot view draws its graph from.
   *
   *  These four take the version ROW's id, not its `version` number: two lanes may both be at
   *  v1, so the number alone stopped identifying a row. */
  getProcessVersion: (id: number, versionId: number) =>
    request<ProcessVersion & { content: Record<string, unknown> }>(
      `/api/projects/${id}/process-versions/${versionId}`,
    ),

  getProcessVersionRaw: (id: number, versionId: number) =>
    request<ProcessVersionRaw>(`/api/projects/${id}/process-versions/${versionId}/raw`),

  /** The whole `.factorial/` folder at a version's pinned commit — the explorer's listing. */
  listConfigFiles: (id: number, versionId: number) =>
    request<ConfigFiles>(`/api/projects/${id}/process-versions/${versionId}/files`),

  /** One config file's text at that pinned commit. The server proves the path is a member of
   *  its own listing before reading, so a path from the client cannot steer the read. */
  readConfigFile: (id: number, versionId: number, path: string) =>
    request<ConfigFileContent>(`/api/projects/${id}/process-versions/${versionId}/files/${path}`),

  /** One config file's text at the `factorial` head, for a change that commits on that head. */
  readConfigBranchFile: (id: number, path: string) =>
    request<ConfigFileContent>(`/api/projects/${id}/config-branch/files/${path}`),

  /** Every agent a version's process names, parsed at its pinned commit. */
  listProcessVersionAgents: (id: number, versionId: number) =>
    request<AgentDetail[]>(`/api/projects/${id}/process-versions/${versionId}/agents`),

  /** Every label the pinned process uses, with its role — and whether the repo defines it. */
  listProjectLabels: (id: number) => request<{ labels: LabelSpec[] }>(`/api/projects/${id}/labels`),

  /** `shells` is what a new agent, skill, MCP server or process starts from: kind to file to
   *  body, with `__NAME__` where the typed name goes. */
  listProcessTemplates: () =>
    request<{ templates: ProcessTemplate[]; shells?: Record<string, Record<string, string>> }>(
      "/api/process-templates",
    ),

  /** Validate raw process.yaml text without storing anything. Always 200 with a verdict. */
  validateProcess: (id: number, content: string) =>
    send<ProcessValidateResult>("POST", `/api/projects/${id}/process-versions/validate`, {
      content,
    }),
};
