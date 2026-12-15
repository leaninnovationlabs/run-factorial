/**
 * The wire models, mirroring `orchestrator/api/schemas/`.
 *
 * Hand-written rather than generated from the OpenAPI document: the surface is small, and a
 * generated client would hide exactly the shapes worth reading. Keys are snake_case because the
 * API's are — re-casing at the boundary would mean every field appears under two names depending
 * on which side of the fetch you are reading.
 */

import type { ReadinessItem, ReadinessKey } from "./config";

export interface Organization {
  slug: string;
  name: string;
  project_count: number;
  runtime_count: number;
  updated_by: string;
  created_at: string;
  updated_at: string;
  /** The reader's role in it; null for the operator's token, and while multi-org is off. */
  role: string | null;
  /** Runs it may have active at one time on the Factorial Managed Key: null when the deployment
   *  provides none, 0 when the key is not available to this organization. */
  managed_sandbox_limit: number | null;
  /** Hours a week on that key: null when the deployment sets no limit. Optional, with
   *  `free_compute`: a page loaded mid-deploy can be newer than the API that answers it. */
  managed_weekly_hours?: number | null;
  /** Whether it gets the deployment's weekly hours: the first organization an account creates. */
  free_compute?: boolean;
  /** With billing on, what lets its work start; null or absent while billing is off, as are
   *  the two dates. */
  billing_access?: "trial" | "paid" | "none" | null;
  trial_ends_at?: string | null;
  paid_until?: string | null;
  billing_customer?: boolean | null;
  trial_days?: number | null;
}

/** One organization with what the reader may do in it (`GET /api/orgs/{org}`): the dashboard
 *  hides what the API would refuse. Every permission for the operator. `settings` is null for a
 *  reader without `org:manage`. */
export interface OrganizationDetail extends Organization {
  settings: Record<string, unknown> | null;
  permissions: string[];
}

/** A built-in role and the `module:action` permissions it holds (`GET /api/roles`). */
export interface Role {
  key: string;
  name: string;
  description: string;
  permissions: string[];
}

/** One key of the closed permission catalogue, in its order (`GET /api/permissions`). */
export interface Permission {
  key: string;
  description: string;
}

export interface Member {
  user_id: number;
  email: string;
  name: string;
  role: string;
  /** False for an account only a password signs in to: nothing proved it owns its email. */
  verified: boolean;
  added_by: string;
  created_at: string;
}

export interface Invite {
  id: number;
  email: string;
  role: string;
  created_by: string;
  created_at: string;
  expires_at: string;
}

/** The answer that creates an invite, the only one that holds its link. `url` is null where the
 *  deployment names no external URL; `path` is then joined to the page's own origin. */
export interface InviteCreated extends Invite {
  path: string;
  url: string | null;
}

export interface InvitePreview {
  organization_slug: string;
  organization_name: string;
  role: string;
  created_by: string;
  expires_at: string;
  /** Whether the signed-in account is the one the invite names. */
  for_you: boolean;
}

export interface Account {
  email: string;
  name: string;
}

export interface ForgeDisplay {
  kind: string;
  name: string;
  origin: string;
  pull_noun: string;
  pull_path: string;
  tree_path: string;
  commit_path: string;
}

/** Where a project's tickets live: `ticket_url` holds `{key}`. Null on a route that does not fill it. */
export interface TrackerDisplay {
  kind: string;
  name: string;
  ticket_noun: string;
  ticket_url: string;
  new_ticket_url: string | null;
}

export interface Project {
  id: number;
  name: string;
  github_repo: string;
  description: string | null;
  settings: Record<string, unknown>;
  active: boolean;
  created_at: string;
  forge?: ForgeDisplay | null;
  tracker?: TrackerDisplay | null;
}

/** `PATCH /api/projects/{id}`. */
export interface ProjectPatched extends Project {
  /** The GitLab secrets removed because the save named another server. */
  removed_secrets?: string[];
}

/** `GET /api/orgs/{org}/projects`: a project and where its tickets come from. */
export interface ProjectListItem extends Project {
  /** Absent on a payload from before the list carried it; that reads as GitHub. */
  ticket_source?: TicketSource | null;
}

/** One project's sums over its whole life, counted as its dashboard counts them under
 *  `span=all` (`api.schemas.ProjectUsageOut`). */
export interface ProjectUsage {
  project_id: number;
  /** Distinct tickets done. */
  done: number;
  /** Done tickets a week since the first admission; null under a day and before any ticket. */
  velocity_per_week: number | null;
  /** The last eight UTC weeks, oldest first; the last is the current week, not over yet. */
  done_by_week: { week_start: string; done: number }[];
  /** Serialized as a string: `Decimal` over JSON, so it keeps its exact scale. */
  cost_usd: string;
  cost_estimated: boolean;
  /** When a run last started or ended; null before the first. */
  last_run_at: string | null;
}

/** `GET /api/orgs/{org}/projects/usage`: the Projects page's sums, as of one clock read. */
export interface ProjectsUsage {
  as_of: string;
  projects: ProjectUsage[];
}

export interface TicketSource {
  id: number;
  project_id: number;
  kind: string;
  external_ref: string;
  webhook_secret_ref: string | null;
  last_polled_at: string | null;
  created_at: string;
}

export interface ProcessVersion {
  id: number;
  project_id: number;
  /** Which lane this snapshot belongs to — the config's own `name:`. */
  process_key: string;
  /** The repository this snapshot was read from. One that is not the project's own is a version
   *  the project no longer offers, and its files are still read from here. */
  source_repo: string;
  /** The commit this snapshot was read from, and its identity. Routes still address a row by
   *  `id`; this is what a reader is shown, because it is the thing that can be looked up. */
  source_commit_sha: string;
  /** When the last sync stopped finding this lane's file, or a sync of another repository ran. A
   *  timestamp means retired, and the rows stay so history is readable. Null is offered only while
   *  `source_repo` is the project's repository. */
  retired_at: string | null;
  /** The ref the sync asked for. A sync with no ref reads the `factorial` branch and records it
   *  here; null means the default branch, which only rows synced before #248 say. */
  source_ref: string | null;
  /** Who adopted this snapshot's commit, when it was a direct push an operator vouched for. */
  adopted_by: string | null;
  /** When a sync last landed on this snapshot. The newest per lane is current. */
  activated_at: string;
  created_at: string;
}

/** One available lane, as the Process config page lists it (`api.schemas.ProcessSummary`). */
export interface ProcessSummary {
  process_key: string;
  /** The lane an issue carrying no process label enters. */
  is_default: boolean;
  /** The exact label that selects this lane, so it can be copied rather than retyped. */
  selection_label: string;
  latest: ProcessVersion;
}

/** What one sync did to one lane. `unchanged` is the outcome that makes the route usable with
 *  several lanes: a commit touching one leaves every other at a commit the project already has. */
export interface ProcessSyncResult {
  process: string;
  outcome: "created" | "unchanged" | "retired";
  /** The row to address in the snapshot routes; null for `retired`. The commit is the call's own
   *  `sha`, which every non-retired row shares. */
  version_id: number | null;
}

export interface ProcessSync {
  sha: string;
  results: ProcessSyncResult[];
  /** One line per referenced agent that does not resolve at the synced sha, deduplicated across
   *  lanes. Empty means sound. */
  agent_warnings: string[];
  /** Set when the commit retired the lane the project defaulted to, so the sync moved the
   *  default to one the commit offers. Null when the default did not move. */
  default_process_moved: DefaultProcessMoved | null;
}

/** Both ends of a default the sync had to re-point. The old lane is retired by the same commit,
 *  which is why the default could not simply be left alone. */
export interface DefaultProcessMoved {
  previous: string;
  now: string;
}

/** One commit between the last known commit and the head. `author_name` is what the pusher's
 *  git config said, which an agent sets freely: show it as claimed. */
export interface ComparedCommit {
  sha: string;
  message: string;
  author_name: string | null;
  authored_at: string | null;
}

export interface ComparedFile {
  path: string;
  status: string;
  /** Null where the forge sent no diff to count. */
  additions: number | null;
  deletions: number | null;
  previous_path: string | null;
}

/** What adopting the `factorial` head would vouch for. */
export interface UnknownHead {
  head_sha: string;
  /** Null when no factory commit sits under the head. */
  known_base: string | null;
  commits: ComparedCommit[];
  files: ComparedFile[];
  total_commits: number;
  files_truncated: boolean;
  compare_url: string;
}

export interface ConfigAdoption {
  sha: string;
  /** False when the head was already known: nothing was recorded, and it was synced again. */
  adopted: boolean;
  sync: ProcessSync | null;
  sync_error: string | null;
}

/** One open issue the admission pass declines, and why. Recomputed per request rather than read
 *  back from the event log, which can say what happened but not whether it still is. */
export interface PendingIssue {
  external_key: string;
  title: string;
  /** The lane the issue selected, when selection got that far. Null for a selection refusal. */
  process_key: string | null;
  /** `not_ready` is the ordinary state of an issue nobody has marked for the factory; the other
   *  three are misconfiguration. */
  reason: "no_default" | "unknown_process" | "ambiguous_process" | "not_ready";
  detail: string;
  /** The leaves of the lane's `entry.when` that are still false, one line each as the evaluator
   *  writes them. Empty for the three refusals: no lane resolved, so nothing was evaluated. */
  awaiting: string[];
  /** The same leaves in words (`predicates/words.py::needs`). Optional: for a moment during a
   *  deploy the dashboard can be newer than the API it talks to, which then sends only
   *  `awaiting`. */
  needs?: string[];
}

export interface RuntimeProvidedSecret {
  name: string;
  runtime_slug: string;
  /** False is the runtime readiness row's blocker: the runtime holds no key of its type. A host-minted type reports true without a stored row. */
  stored: boolean;
  /** Open tickets pinned to a snapshot that still reads the project copy — config is pinned
   *  per ticket, so the latest version naming the runtime does not retire the copy for them. */
  open_tickets_reading_copy: number;
}

/** How a run is supplied a project secret (decision 75): the agent's environment, or a header a
 *  cloud sandbox's egress proxy sets on one host. */
export type SandboxDelivery = "header" | "env";

export interface SecretDelivery {
  name: string;
  mode: SandboxDelivery;
  host: string | null;
  header: string | null;
}

/** How a run is supplied a secret, as a write or a change sends it. */
export interface SecretDeliveryWrite {
  sandbox_delivery?: SandboxDelivery;
  egress_host?: string;
  egress_header?: string;
}

/** A secret write: the value, and how a run is supplied it. Replaces the whole row. */
export interface SecretWrite extends SecretDeliveryWrite {
  value: string;
}

export interface ProjectDetail extends Project {
  ticket_source: TicketSource | null;
  /** The repo-side rows `GET /readiness` will return, so the page holds their places from its
   *  first paint. */
  probe_keys?: ReadinessKey[];
  /** Every lane a ticket could be admitted into right now. Retired lanes are absent. */
  processes: ProcessSummary[];
  /** The lane an issue carrying no process label enters. Null means every issue must name one,
   *  which is allowed. */
  default_process: string | null;
  ticket_count: number;
  open_ticket_count: number;
  exited_ticket_count: number;
  secret_names: string[];
  /** Every key the pinned manifests declare, `GH_TOKEN` included — the Secrets section's rows. */
  declared_secrets: string[];
  /** The vendor key the process's runtime owns outright (decision 36): the project store is
   *  never read for it, so the section labels the row instead of asking for a value. */
  runtime_provided_secrets: RuntimeProvidedSecret[];
  secret_deliveries: SecretDelivery[];
  /** The hosts every sandbox run of this deployment may reach. No project can remove one. */
  allowed_egress: string[];
  /** What a new project's egress list starts with; an operator may remove any of them. */
  default_egress: string[];
  /** Each known host's label, by host (the deployment's `egress_host` table). */
  egress_purposes: Record<string, string>;
  /** The project's own note on a host it lists, by host: display text, shown over the purpose. */
  egress_notes: Record<string, string>;
  /** The Add menu's entries: hosts added together, in the table's order. */
  egress_menu: { label: string; hosts: string[] }[];
  /** The forge, model API, permitted MCP and gateway hosts this project's sandbox runs reach
   *  beyond its egress list; `when_used` marks one reached only when an agent uses it. Empty
   *  when no lane runs in a sandbox. */
  always_egress: { host: string; purpose: string; when_used: boolean }[];
  /** Empty means the project can be activated. The server computes this the same way it
   *  enforces it, so the Activate button and the API can never disagree. */
  blockers: string[];
  /** Advisory, best-effort readiness facts ("not checked" notes when a pinned manifest could
   *  not be read). Never gates activation — render, don't disable. */
  warnings: string[];
  /** The same facts as `blockers` + `warnings`, one row per requirement including the passing
   *  ones, addressed by `key` rather than by position. `blockers` is a projection of these.
   *  The repo-side rows are NOT here — they cost a live GitHub call each, so they answer on
   *  `ProjectReadiness` and this page does not wait for them. */
  readiness: ReadinessItem[];
}

/** The readiness rows whose verdict is a live GitHub read (`GET /projects/{id}/readiness`).
 *
 *  None of them can ever be `blocked` — a live call must not be able to refuse an activation —
 *  so nothing on the page waits for this: the overview, or a probed section's page, asks for it
 *  and fills in. */
export interface ProjectReadiness {
  readiness: ReadinessItem[];
  warnings: string[];
}
