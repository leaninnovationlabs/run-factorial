/**
 * The wire models, mirroring `orchestrator/api/schemas/`.
 *
 * Hand-written rather than generated from the OpenAPI document: the surface is small, and a
 * generated client would hide exactly the shapes worth reading. Keys are snake_case because the
 * API's are — re-casing at the boundary would mean every field appears under two names depending
 * on which side of the fetch you are reading.
 */

import type { ProcessSync } from "./projects";
import type { LintWarning } from "./requests";

export type ComponentKind = "agent" | "skill" | "mcp";

/** One file the catalog could contribute, with everything the explorer needs to draw it
 *  (`api.schemas.FileProposalOut`). */
export interface FileProposal {
  path: string;
  body: string;
  component: string;
  kind: ComponentKind;
  variant: string | null;
  version: number;
  /** The markers this file used and their values. The client compares them after a config edit
   *  to decide whether a body it has edited has gone stale
   *  (`components/process/explorer/bundleDraft.ts`'s `reconcile`); the server never trusts the
   *  copy that comes back, because it recomputes the proposal at submit anyway. */
  facts: Record<string, string>;
  /** Already in the target repo. Shown, locked, and never written — the never-overwrite rule
   *  made visible, because an unexplained absence reads as a bug. */
  present_in_repo: boolean;
}

export interface VariantOffer {
  variant: string;
  summary: string;
  offered: boolean;
  default_on: boolean;
  reason: string | null;
  paths: string[];
}

export interface ComponentProposal {
  name: string;
  kind: ComponentKind;
  variants: VariantOffer[];
  present_in_repo: boolean;
  /** The config names this component. A shared skill or MCP server is here because a manifest
   *  declares it, which must read differently. */
  referenced: boolean;
}

/** What a commit from this content would create under `.factorial/`, before the operator commits to it.
 *  Reads the repo; writes nothing (`POST /projects/:id/config-preview`). */
export interface ConfigPreview {
  files: FileProposal[];
  components: ComponentProposal[];
}

/** One file the operator assembled into the bundle (`api.schemas.SelectedFileIn`). */
export interface SelectedFile {
  path: string;
  body: string;
}

/** A file the `factorial` branch already has, rewritten by the operator (`api.schemas.ConfigEditIn`). */
export interface ConfigEdit {
  path: string;
  body: string;
  /** The git blob the edit started from. */
  base_sha: string;
}

/** What restoring the config folder to a synced version would do to the branch head
 *  (`api.schemas.RestorePreviewOut`). */
export interface RestorePreview {
  target_sha: string;
  /** The head the preview was read against; a restore sends it back. */
  head_sha: string;
  writes: string[];
  deletes: string[];
  /** Processes the head offers and the version does not: the sync retires them. */
  retires: string[];
  /** The head already holds the version's folder. */
  unchanged: boolean;
}

/** One thing a commit of the draft would be refused for (`api.schemas.DraftProblemOut`). */
export interface DraftProblem {
  /** The config file it is in; null for the process text itself, or for a refusal about the
   *  branch. */
  path: string | null;
  message: string;
  hint: string | null;
  /** The path into the file the problem names, and its lines there (1-based, inclusive), when
   *  the server found them. */
  where?: string | null;
  line?: number | null;
  end_line?: number | null;
}

/** A commit's own checks on a draft, as a verdict (`api.schemas.DraftCheckOut`). */
export interface DraftCheck {
  valid: boolean;
  problems: DraftProblem[];
  warnings: LintWarning[];
  would_write: string[];
  would_delete: string[];
}

/** A file the `factorial` branch has, removed by the operator (`api.schemas.ConfigDeleteIn`). */
export interface ConfigDelete {
  path: string;
  /** The git blob the operator saw. */
  base_sha: string;
}

export interface ConfigCommitResult {
  sha: string;
  /** The commit on GitHub. */
  url: string;
  branch: string;
  /** False when the branch already held the draft: nothing was written, and `sha` is the head
   *  that was synced again. */
  committed: boolean;
  components: ComponentProposal[];
  /** Every path the commit wrote, stubs included. */
  written: string[];
  /** Every path the commit removed. Absent from a server older than this client. */
  deleted?: string[];
  /** Null when the sync failed after the commit landed; `sync_error` then says why. */
  sync: ProcessSync | null;
  sync_error: string | null;
}

/** The branch `POST /config-branch` seeded, empty but for a README. */
export interface ConfigBranchResult {
  branch: string;
  sha: string;
}

export type ReadinessKey =
  | "app_access"
  | "github_connection"
  | "github_webhook"
  | "config_branch"
  | "config_branch_rules"
  | "ticket_source"
  | "tracker"
  | "tracker_webhook"
  | "tracker_users"
  | "process_config"
  | "secrets"
  | "labels"
  | "branch_protection"
  | "ci_workflows"
  | "gate_approvers"
  | "runtime";

/** A project's own App, its own token, or the deployment's App (`factorial`). */
export type GitHubMode = "app" | "token" | "factorial";

/** A project's GitHub credentials as the API reads them back: whether each secret is stored, never
 *  its value. `mode` is null before one is chosen. */
export interface GitHubConnection {
  mode: GitHubMode | null;
  app_id: string;
  bot_login: string;
  installations: Record<string, number>;
  private_key_set: boolean;
  webhook_secret_set: boolean;
  token_set: boolean;
  /** Where GitHub is told to deliver this project's webhooks; empty before a mode is chosen. */
  webhook_url: string;
  /** A GitHub Enterprise Server origin; empty is github.com. */
  base_url?: string;
  ca_bundle_set?: boolean;
}

/** One scope a project's GitHub App or token must grant, from the profile every mint requests. */
export interface GitHubPermission {
  scope: string;
  access: string;
}

/** A blank secret keeps the stored one, so a field the operator did not type is left out. */
export interface GitHubConnectionIn {
  mode: GitHubMode;
  app_id?: string;
  private_key?: string;
  webhook_secret?: string;
  token?: string;
  bot_login?: string;
  /** Empty restores github.com; left out keeps the stored one. */
  base_url?: string;
  /** PEM; empty clears it, left out keeps the stored one. */
  ca_bundle?: string;
  /** `factorial` only: the repositories the person chose, each on their own GitHub sign-in's
   *  list. Issues come from `repository` when the second is null. */
  repository?: string;
  intake_repository?: string | null;
}

/** The deployment's GitHub App, and what the reader's own sign-in to it proved. */
export interface GitHubApp {
  available: boolean;
  slug: string;
  /** Null without a current sign-in. */
  login: string | null;
  repositories: { id: number; full_name: string }[];
  /** GitHub listed more than was read. */
  truncated: boolean;
  expires_at: string | null;
}

/** A credential to list repositories with: typed beside its host, or a project's stored one, with
 *  `project_id` and nothing else. */
export interface RepositorySearchIn {
  kind: "app" | "token" | "gitlab";
  project_id?: number;
  base_url?: string;
  ca_bundle?: string;
  app_id?: string;
  private_key?: string;
  token?: string;
}

export interface RepositorySearch {
  repositories: { full_name: string; private: boolean; default_branch: string | null }[];
  truncated: boolean;
}

/** One configuration requirement's verdict.
 *
 *  `unknown` is not a soft `blocked`: every GitHub-backed probe degrades rather than raising, so
 *  an unconfigured App or a timeout resolves here. Rendering it as a cross would send someone to
 *  fix working configuration, so it gets its own neutral treatment. */
export interface ReadinessItem {
  key: ReadinessKey;
  /** Which lane this row is about, when the requirement is lane-specific. Only `runtime` sets
   *  one, so rows are identified by `key` + `process`, never by `key` alone. */
  process: string | null;
  /** The slug that process names. Only `runtime` rows set one. */
  runtime_slug: string | null;
  /** The slug again, set only when no runtime has it: the row offers a switch. */
  missing_runtime?: string | null;
  /** The logins with no tracker user. Only a `tracker_users` row that warns sets them. */
  missing_logins?: string[] | null;
  state: "ok" | "blocked" | "warn" | "unknown";
  summary: string;
  detail: string | null;
  /** A shell command to copy, for rows whose fix is outside the App's granted permissions. */
  remedy: string | null;
  /** A GitHub settings page, when the fix lives there rather than in a command. Only
   *  `app_access` sets one — and only an account owner can open it. */
  link: string | null;
  /** The rules this row is the verdict of, one by one. The two branch rows carry them once their
   *  read succeeded, and `app_access` one per repository when the project reads two; the rows
   *  the pages make up themselves leave it out. */
  checks?: ReadinessCheck[];
}

/** One setting a branch row reads, with the fix for it alone when it fails. */
export interface ReadinessCheck {
  key: string;
  title: string;
  description: string;
  passed: boolean;
  /** A shell command that changes this setting and no other. */
  remedy: string | null;
  /** A GitHub settings page, for a fix no command can make safely. */
  link: string | null;
}
