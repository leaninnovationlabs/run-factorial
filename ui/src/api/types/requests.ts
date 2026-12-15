/**
 * The wire models, mirroring `orchestrator/api/schemas/`.
 *
 * Hand-written rather than generated from the OpenAPI document: the surface is small, and a
 * generated client would hide exactly the shapes worth reading. Keys are snake_case because the
 * API's are — re-casing at the boundary would mean every field appears under two names depending
 * on which side of the fetch you are reading.
 */

import type { RequestResult } from "./tickets";

// --- request bodies ---------------------------------------------------------------------------

export interface ProjectIn {
  name: string;
  github_repo: string;
  description?: string | null;
  settings?: Record<string, unknown>;
}

/** Entries to add to and remove from one settings list, applied on the server to its current
 *  value — `PATCH /projects/{id}/permits`. */
export interface ListChange {
  add?: string[];
  remove?: string[];
}

/** Notes to set by host (an empty note deletes one), and hosts whose note to delete. */
export interface NotesChange {
  set?: Record<string, string>;
  remove?: string[];
}

export interface PermitsChange {
  runtime_allowlist?: ListChange;
  egress_allowlist?: ListChange;
  egress_notes?: NotesChange;
}

export interface ProjectPatch {
  name?: string;
  description?: string | null;
  github_repo?: string;
  settings?: Record<string, unknown>;
}

export interface TicketSourceIn {
  /** Any installed tracker's kind (`GET /api/trackers`); `github` when absent. */
  kind?: string;
  external_ref: string;
  webhook_secret_ref?: string | null;
}

/** One input of a tracker's connection form, as the tracker states it. */
export interface SettingFieldOut {
  name: string;
  label: string;
  kind: "url" | "text" | "email" | "choice" | "pem";
  required: boolean;
  help: string;
  choices: string[];
  default: string | null;
}

/** An installed tracker, as the ticket-source form draws it (`GET /api/trackers`). */
export interface TrackerOut {
  kind: string;
  name: string;
  code_host: boolean;
  ref_label: string;
  ref_example: string;
  /** The secrets its connection stores, each by name. */
  credentials: string[];
  settings_key: string | null;
  fields: SettingFieldOut[];
  webhook: boolean;
  /** Which of `credentials` signs its webhook deliveries; null without a webhook. */
  webhook_credential: string | null;
  /** How many assignees one ticket holds; null for no limit. */
  max_assignees: number | null;
  labels_defined_on_use: boolean;
}

/** Which of a tracker's credentials are stored, never a value; its non-secret settings; and the
 *  URL its webhook is registered at, empty when it has none or the deployment has no address. */
export interface TrackerConnectionOut {
  kind: string;
  stored: Record<string, boolean>;
  settings: Record<string, unknown>;
  webhook_url: string;
}

/** `PUT /api/projects/{id}/tracker-connection`: every credential at once, and the settings;
 *  `settings` absent keeps the stored ones. */
export interface TrackerConnectionIn {
  values: Record<string, string>;
  settings?: Record<string, unknown> | null;
}

/** A code-host login, its user on the tracker, and the tracker's name for that user (null when
 *  the tracker does not know the id or did not answer). */
export interface TrackerUserOut {
  login: string;
  user: string;
  name: string | null;
}

export interface TrackerUsersOut {
  entries: TrackerUserOut[];
}

/** Someone the tracker can assign, as a search finds them. */
export interface TrackerPersonOut {
  id: string;
  name: string;
}

/** `PATCH /api/projects/{id}/tracker-users`, applied to the map as it stands. */
export interface TrackerUsersChange {
  set?: Record<string, string>;
  remove?: string[];
}

export interface ToolCall {
  tool: string;
  target: string | null;
  /** `null` while the call is still outstanding — a live run's last call has no result yet. */
  ok: boolean | null;
  result: string | null;
  /** `AskUserQuestion` only: the agent's questions and the human's answers, as plain text. */
  question: string | null;
  answer: string | null;
}

export interface ActivityTurn {
  index: number;
  /** Free-form model output, unlike tool fields. Truncated server-side. */
  text: string[];
  thinking: string[];
  tools: ToolCall[];
}

/** One published URL. `service` is null for a URL an outside producer published. */
export interface PreviewLink {
  service: string | null;
  url: string;
}

export type PreviewStatus = "none" | "starting" | "ready" | "failed" | "stopping" | "stopped";

/** A declared file's statuses (decision 71): `pending` until the worker has looked. */
export type OutputStatus = "pending" | "published" | "missing" | "ambiguous" | "lookup_failed";

/** One entry of a run's outputs: a file its step declares (`preview.files`), as the worker recorded
 *  it for the run. `kind` is open: a kind the dashboard does not know still shows by its label and
 *  links. */
export interface OutputEntry {
  kind: string;
  /** The declared path template; for a file a pattern matched, the template and the path joined
   *  by `#`. It names the entry across attempts. */
  key: string;
  label: string;
  status: OutputStatus;
  path: string | null;
  commit: string | null;
  size: number | null;
  /** Over the size the API serves: linked on GitHub, never framed. */
  too_large: boolean;
  matches: string[];
  reason: string | null;
  /** The signed link the frame loads, relative to the API; only for a file it will serve. */
  url: string | null;
  github_url: string | null;
  /** Whether this attempt changed the file; null where the record could not tell. */
  changed: boolean | null;
  /** The pattern's label, on every entry a pattern gives; null for a file named exactly. */
  group: string | null;
  /** How many files the pattern matched, shown or not. */
  group_total: number | null;
  /** The pattern's folder on GitHub at the attempt's commit, where every file it matched is. */
  group_url: string | null;
}

/** A path the step left on its branch, linked on GitHub; listed, never served. */
export interface ChangedFile {
  path: string;
  github_url: string;
  /** Lines added and removed; null or absent where the record has no counts. */
  additions?: number | null;
  deletions?: number | null;
}

/** `GET /step-runs/{id}/outputs`: each declared file, in declaration order. */
export interface RunOutputs {
  step_run_id: number;
  entries: OutputEntry[];
  /** The record reached GitHub's comparison limit, so a file may be missing from it. */
  cut_off: boolean;
  /** Every path the record holds that is still on the branch, sorted. */
  changed_files: ChangedFile[];
}

/** `GET /step-runs/{id}/preview`: one run's preview, never "the ticket's latest". */
export interface RunPreview {
  step_run_id: number;
  /** First-declared service first. Empty: nothing is published — not yet, or withdrawn. */
  urls: PreviewLink[];
  status: PreviewStatus;
  /** Why it failed or stopped. It may quote the sandbox's output: show it as text. */
  reason: string | null;
  /** Set when the organization's hours or plan refused the start. Optional: an older API omits it. */
  code?: "no_hours" | "no_plan" | null;
  /** The run's own sandbox serves this step's preview (`preview.services`). */
  served_by_runtime: boolean;
  startable: boolean;
  /** Why Start is not offered, for a runtime-served step. */
  unavailable: string | null;
  head_sha: string | null;
  uncommitted: boolean;
  /** When it closes for idle unless someone keeps it; null while its run is live or nothing serves. */
  stops_at: string | null;
  /** A live or open session shares its sandbox: the app's server reaches only its own ports. */
  beside_session: boolean;
  /** Its sandbox renewed at E2B's cap, and the loop is starting it again. */
  renewing: boolean;
  /** Serving now, so Restart is offered. */
  restartable: boolean;
}

/** `POST /step-runs/{id}/changes`: the request, and what the pass it woke made of it. */
export interface ChangeRequestResult extends RequestResult {
  request_id: number;
  /** `accepted`: the gate rejected and the rework is starting. `pending`: the pass has not
   *  reached it yet. `refused`: the loop could not honour it, and `reason` says why. */
  outcome: "pending" | "accepted" | "refused";
  reason: string | null;
}

/** `POST /step-runs/{id}/conflict-fix`: `outcome` and `reason` as for a change request, with the
 *  reasons `no_fix_step`, `no_pull_request`, `already_merged`, `forced`, `mergeable`, `newer_attempt` and
 *  `unsafe_branch`. */
export type ConflictFixResult = ChangeRequestResult;

/** `POST /step-runs/{id}/complete` and its poll: a Force complete and what the loop made of it
 *  (decision 78). `refused` carries `reason`, and every false leaf in `failures` when the
 *  postconditions do not hold. */
export interface CompletionResult extends RequestResult {
  request_id: number;
  outcome: "pending" | "accepted" | "forced" | "refused";
  reason: string | null;
  failures: string[];
  /** A person may continue past this refusal, having read `failures`. */
  overridable: boolean;
}

/** A run's latest dashboard approval, at the commit it was given on (`api.schemas.ApprovalOut`). */
export interface Approval {
  approved_by: string;
  at: string;
  head_sha: string;
}

/** `GET /step-runs/{id}/review` (`api.schemas.ReviewOut`): what Approve would approve, read live
 *  off the forge. `offered` when Approve applies to the run at all, and `refusal` when a press now
 *  would be refused, null when it would be accepted. A step whose postconditions do not call
 *  `request_approval()` reads `awaits_review: false` and nothing else. `head_sha` and `branch` are
 *  null, and `pushed` false, when Approve is not offered or a refusal was decided without the
 *  forge. */
export interface Review {
  awaits_review: boolean;
  branch: string | null;
  head_sha: string | null;
  /** This run moved the step's branch since it was spawned. On a lane whose steps share a branch,
   *  a head alone may be the earlier step's. Wording only: it never refuses a press. */
  pushed: boolean;
  approval: Approval | null;
  offered: boolean;
  refusal: string | null;
}

export interface RunActivityResponse {
  step_run_id: number;
  runtime_run_id: string;
  turns: ActivityTurn[];
  milestones: string[];
  outcome: string | null;
  cost_usd: number | null;
  truncated: boolean;
}

export interface LintWarning {
  code: string;
  loc: string;
  msg: string;
  /** The lines `loc` names in the text that was checked (1-based, inclusive), when found. */
  line?: number | null;
  end_line?: number | null;
}

/** One of the parser's problems, with the lines it is about (`api.schemas.ConfigIssueOut`). */
export interface ConfigIssue {
  message: string;
  /** The path into the YAML it names, for a problem with no line. */
  where: string | null;
  line: number | null;
  end_line: number | null;
}

/** Verdict from the validate-only endpoint: errors are the parser's (unusable), warnings the
 *  lint layer's (parses green, would misbehave). `issues` is `errors` split into its problems,
 *  each with its lines; a server older than this client sends none. */
export interface ProcessValidateResult {
  valid: boolean;
  errors: string[];
  issues?: ConfigIssue[];
  warnings: LintWarning[];
  /** The server's parsed read of the text, when valid — what previews draw from. */
  content?: Record<string, unknown> | null;
}

/** `api.schemas.ProcessTemplateOut`: a whole process file the editor starts from. */
export interface ProcessTemplate {
  key: string;
  title: string;
  description: string;
  /** Every process file in the template's folder, in name order; an import writes them all. */
  lanes: TemplateLane[];
}

/** `api.schemas.TemplateLaneOut`: one lane of a template, one process file of its folder. */
export interface TemplateLane {
  key: string;
  /** Comments included. The editor sets its own `runtime:` line on it. */
  yaml: string;
  /** The parse, in a version snapshot's shape, for the gallery's graph. */
  content: Record<string, unknown>;
  /** What a first commit of it would write for each agent it names. */
  agents: AgentDetail[];
}

/** One file of the pinned `.factorial/` (`api.schemas.ConfigFileOut`). */
export interface ConfigFile {
  path: string;
  kind: "process" | "agent" | "prompt" | "skill" | "mcp" | "other";
  /** How this file stands against the repo's head. `unknown` when the head could not be read —
   *  never an optimistic `same`, because a silent "no drift" is the one wrong answer here. */
  drift: "same" | "differs" | "added" | "removed" | "unknown";
  /** Why this file cannot be used, if it cannot. Only agent manifests carry one, and only for
   *  agents the pinned process actually names. */
  warning: string | null;
  /** The git blob at the pinned commit, sent back as an edit's base. Null for a file only the
   *  head has. */
  sha: string | null;
}

export interface ConfigFiles {
  config_dir: string;
  pinned_sha: string;
  /** Null when the head could not be read, which is also when every `drift` is `unknown`. */
  head_sha: string | null;
  files: ConfigFile[];
}

export interface ConfigFileContent {
  path: string;
  content: string;
  /** Set only for a read at the `factorial` head: that head, and the file's blob there. */
  head_sha?: string | null;
  blob_sha?: string | null;
}

/** `GET /process-versions/{id}/agents`: one agent a version's process names, read at its pinned
 *  commit. When the manifest does not resolve, only `name` and `warning` are set. */
export interface AgentDetail {
  name: string;
  warning: string | null;
  model: string | null;
  max_turns: number | null;
  skills_local: string[];
  skills_shared: string[];
  /** Server names from `.mcp.json`. */
  mcp: string[];
  secrets: string[];
  /** Null when the manifest asks for nothing, which means the default profile — not no access. */
  permissions: Record<string, string> | null;
}

export interface ProcessVersionRaw {
  content: string;
  /** "repo" = the file at the pinned commit, comments intact; "snapshot" = re-emitted parse. */
  source: "repo" | "snapshot";
}

export interface LabelSpec {
  name: string;
  color: string;
  description: string;
  /** null when the project has no GitHub connection: expected, not verified. */
  exists: boolean | null;
}

/** Who a mint from this browser would record (`api.auth.Minter`). The session wins over a bearer. */
export interface McpMinter {
  email: string | null;
  via: "session" | "api_token";
  /** A session signed in more than 24 hours ago: the API refuses a mint with 403 until a fresh
   *  sign-in, never 401, which would sign the reader out. */
  reauth_required: boolean;
}

/** One MCP token (`api.schemas.McpTokenOut`). Never the token or its jti. */
export interface McpTokenRow {
  id: number;
  label: string;
  access: "read" | "write";
  created_by: string;
  minted_via: "session" | "api_token";
  created_at: string;
  expires_at: string;
  revoked_at: string | null;
  revoked_by: string | null;
  last_used_at: string | null;
  last_used_client: string | null;
  last_used_ip: string | null;
  /** `rotated`: signed under an API token this deployment no longer holds, so it no longer works. */
  state: "active" | "expired" | "revoked" | "rotated";
}

export interface McpTokenIndex {
  minter: McpMinter;
  /** The address a client is pointed at. */
  mcp_url: string;
  tokens: McpTokenRow[];
}

export interface McpTokenMintIn {
  label: string;
  access: "read" | "write";
}

/** The one answer that carries the token itself. */
export interface McpTokenMinted {
  token: string;
  row: McpTokenRow;
}

export interface McpTool {
  name: string;
  title: string | null;
  description: string;
  scope: "factorial:read" | "factorial:write";
  destructive: boolean;
}

export interface Version {
  revision: string | null;
}

export interface McpToolCatalog {
  tools: McpTool[];
}
