/**
 * The wire models, mirroring `orchestrator/api/schemas/`.
 *
 * Hand-written rather than generated from the OpenAPI document: the surface is small, and a
 * generated client would hide exactly the shapes worth reading. Keys are snake_case because the
 * API's are — re-casing at the boundary would mean every field appears under two names depending
 * on which side of the fetch you are reading.
 */

import type { ForgeDisplay } from "./projects";

// --- runtimes ---------------------------------------------------------------------------------

/**
 * `db.models.RuntimeType`. The family (`codex_*` / `claude_*`) decides which adapter executes and
 * which manifest `runtime.kind` a process may pair it with; the suffix decides how it signs in.
 * A subscription is connected by device login for codex and by a pasted `claude setup-token`
 * for claude, which has no device flow (the login route answers 409 for it).
 */
export type RuntimeType =
  | "codex_api"
  | "codex_subscription"
  | "codex_bedrock"
  | "claude_api"
  | "claude_subscription";

/**
 * An operator-owned substrate a target repo's `process.yaml` references by slug
 * (`api.schemas.RuntimeOut`). Slug and type are immutable after create — repos name the slug,
 * and credentials are shaped by the type — so a PATCH carries neither.
 *
 * `credentials` is every credential's name and the row's own clocks, nothing more: a value
 * leaves the store into a run and nowhere else, so there is no field a page could echo.
 * `credential_names` is the same list as names alone, for the callers that need only that.
 */
export interface Runtime {
  id: number;
  slug: string;
  name: string;
  type: RuntimeType;
  /** A per-type bag: `isolation`, on Bedrock its `region`/`model`, and on an E2B runtime its `template` build. */
  details: Record<string, unknown>;
  /** Operator notes, flat string to string. Edited as rows on the runtime page; no run ever
   *  reads it. */
  metadata: Record<string, string>;
  credential_names: string[];
  credentials: RuntimeCredential[];
  /** Projects whose latest process version names this slug — the same rule
   *  `GET /api/runtimes/{id}/projects` reads. */
  connected_projects: number;
  /** The newest run on this runtime that failed or idled on a refused credential. */
  last_auth_failure: AuthFailure | null;
  /** Whose sandbox key an E2B runtime runs on. A managed one stores no key and no template. */
  sandbox_key: "own" | "managed";
  /** The build a sandbox boots: `details.template` for an own runtime, the deployment's build
   *  for a managed one. */
  template: string | null;
  /** For a managed runtime that cannot start a sandbox, why. */
  sandbox_gap: string | null;
  created_at: string;
  updated_at: string;
}

/** `api.schemas.AuthFailureOut`. `ticket` is `<owner/repo>#<issue>`. */
export interface AuthFailure {
  at: string;
  reason: string;
  ticket: string;
  ticket_id: number;
}

/** `api.schemas.CredentialCheckOut`: `detail` is a fixed sentence, never the vendor's body. */
export interface CredentialCheck {
  ok: boolean;
  detail: string;
}

/** `POST /api/runtimes/{id}/test-credential`. `local`: a codex subscription's stored login was
 *  read for its expiry, and OpenAI was not asked. `e2b`: an E2B runtime's team key. */
export interface CredentialTest extends CredentialCheck {
  local: boolean;
  e2b: CredentialCheck | null;
}

/** One project bound to a runtime (`GET /api/runtimes/{id}/projects`). */
/** `api.schemas.RuntimeTemplateBuildOut`: a ready build in an E2B runtime's team. */
export interface RuntimeTemplateBuild {
  pin: string;
  template: string;
  build_id: string;
  created_at: string;
  cpu_count: number;
  memory_mb: number;
  matches_harness: boolean;
  /** Whether it passed the session smoke: the worker refuses every other build. */
  verified: boolean;
}

export interface RuntimeProject {
  id: number;
  name: string;
  github_repo: string;
  /** Absent on a payload from before the list carried it; that reads as GitHub. */
  forge?: ForgeDisplay | null;
}

/** `api.schemas.RuntimeCredentialOut`. `updated_at` moves when the value is replaced;
 *  `created_at` is when it was first stored. */
export interface RuntimeCredential {
  name: string;
  created_at: string;
  updated_at: string;
}

export interface RuntimeIn {
  slug: string;
  name: string;
  type: RuntimeType;
  details?: Record<string, unknown>;
  metadata?: Record<string, string>;
  /** Credential name to value, stored with the row in the same request. Write-only. */
  credentials?: Record<string, string>;
}

/** `POST /api/orgs/{org}/runtimes/check`: the keys are tested before any runtime exists. */
export interface RuntimeCheckIn {
  type: RuntimeType;
  details: Record<string, unknown>;
  credentials: Record<string, string>;
}

export interface RuntimeCheckOut {
  model: CredentialCheck;
  local: boolean;
  e2b: CredentialCheck | null;
  templates: RuntimeTemplateBuild[];
}

/** `GET /api/runtime-options`: `<runtime.type>@<details.isolation>` entries, sorted. */
export interface RuntimeOptions {
  offered: string[];
  /** The `<type>@e2b` offers the Factorial-managed sandbox key covers; empty when the deployment
   *  provides none. */
  managed_sandbox: string[];
  /** Whether a claude_api runtime may use the Factorial Claude key. */
  managed_model?: boolean;
}

/** A present `details` or `metadata` replaces the whole map. */
export interface RuntimePatch {
  name?: string;
  details?: Record<string, unknown>;
  metadata?: Record<string, string>;
}

/** A device-auth login the API started (`POST /runtimes/:id/login`, 202). The code is shown to
 *  the operator and goes nowhere else — the server writes it to no event and no log. */
export interface RuntimeLogin {
  session_id: string;
  verification_url: string;
  user_code: string;
  expires_at: string;
}

export type RuntimeLoginState = "pending" | "complete" | "failed" | "expired";

export interface RuntimeLoginStatus {
  session_id: string;
  status: RuntimeLoginState;
  /** The stderr tail on `failed`; null otherwise. */
  detail: string | null;
}
