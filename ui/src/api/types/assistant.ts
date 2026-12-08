/**
 * The wire models, mirroring `orchestrator/api/schemas/`.
 *
 * Hand-written rather than generated from the OpenAPI document: the surface is small, and a
 * generated client would hide exactly the shapes worth reading. Keys are snake_case because the
 * API's are — re-casing at the boundary would mean every field appears under two names depending
 * on which side of the fetch you are reading.
 */

import type { ConfigEdit } from "./config";

// --- The assistant's settings (`api.schemas.AssistantSettingsOut`) ----------------------------------

/** Decimals travel as strings, to keep their scale. */
export interface AssistantSettings {
  enabled: boolean;
  backend: string;
  auth_mode: string;
  model: string;
  effort: "low" | "medium" | "high";
  turn_budget_usd: string;
  max_steps: number;
  daily_budget_usd: string;
  /** Everyone's spend together in one day; null sets no cap. */
  organization_daily_budget_usd: string | null;
  bedrock_region: string;
}

export interface AssistantBackend {
  kind: string;
  label: string;
  auth_modes: string[];
  /** auth mode -> the model a switch to it starts from. */
  default_models: Record<string, string>;
}

/** The stored credential's provenance, never the credential. */
export interface AssistantCredential {
  set: boolean;
  updated_by: string | null;
  updated_at: string | null;
}

/** What the assistant's process last found when it checked its backend. */
export interface AssistantStatus {
  ok: boolean;
  message: string | null;
  version?: string | null;
  at?: string | null;
}

/** One stored credential's place and provenance (`api.schemas.AssistantStoredCredentialOut`). */
export interface AssistantStoredCredential {
  backend: string;
  auth_mode: string;
  updated_by: string;
  updated_at: string;
}

export interface AssistantSettingsOut {
  settings: AssistantSettings;
  /** Every stored credential, the saved backend and auth mode's among them. */
  credentials: AssistantStoredCredential[];
  /** The sign-ins a person may switch to, as `<backend>:<auth_mode>`; `backends` adds the saved
   *  one when the list dropped it. Absent from an API older than the list. */
  offered?: string[];
  backends: AssistantBackend[];
  /** Same gate as POST …/messages: enabled plus credential or Bedrock mint. */
  ready_to_send: boolean;
  status: AssistantStatus | null;
}

/** `GET …/settings/assistant/ready`: what the chat shows a reader who cannot read the settings. */
export interface AssistantReadyOut {
  enabled: boolean;
  credential_set: boolean;
  /** Changes with the credential, so a chat holding a refusal sees the fix. */
  credential_updated_at: string | null;
  ready_to_send: boolean;
  /** The sentence a send would be refused with. Absent from an API older than the field. */
  refusal?: string | null;
  /** Whether the saved backend takes an image attached to a message. Absent from an older API,
   *  which is read as yes: the API refuses an image itself. */
  accepts_images?: boolean;
}

/** Something on the dashboard a person pointed at (`api.schemas.ChatPointedIn`). */
export interface ChatPointed {
  label: string;
  text: string;
  page?: string | null;
  href?: string | null;
  anchor?: string | null;
  file?: string | null;
  lines?: [number, number] | null;
}

/** A file attached to a message, its bytes in base64 (`api.schemas.ChatAttachmentIn`). */
export interface ChatAttachmentIn {
  name: string;
  data: string;
}

export interface ChatItem {
  id: number;
  turn_id: number | null;
  kind: string;
  payload: Record<string, unknown>;
  final: boolean;
  rev: number;
}

export type ChatTurnStatus = "queued" | "running" | "done" | "failed" | "cancelled" | "interrupted";

export interface ChatTurn {
  id: number;
  status: ChatTurnStatus;
  stop_reason: string | null;
  failure_reason: string | null;
  failure_message: string | null;
  cost_usd: string | null;
  cost_source: string | null;
}

export interface ChatItems {
  items: ChatItem[];
  turn: ChatTurn | null;
}

// --- The assistant's conversations (`api.schemas.ChatConversationOut`) and the cards its items
// carry. A card's payload is written by `mcp_server/chat/tools.py` or `assistant/proposals.py`;
// what a model put in one is read as text, never as markup.

export interface ChatConversation {
  id: number;
  title: string | null;
  created_at: string;
  updated_at: string;
  archived_at: string | null;
}

/** `factorial_ui_show`'s card: a dashboard route, and the control on it to point at. */
export interface ShowMePayload {
  path: string;
  anchor: string | null;
  note: string | null;
}

export interface ChartSeries {
  name: string;
  values: number[];
}

/** `factorial_chart`'s card: one value per `x` label in each series. */
export interface ChartPayload {
  kind: "line" | "bar" | "grouped_bar";
  title: string;
  unit: "USD" | "minutes" | "hours" | "tickets" | "tokens";
  x: string[];
  series: ChartSeries[];
  source: string;
}

/** `factorial_editor_open`'s card, which `GET /api/assistant/drafts/{item id}` returns. A file
 *  with no body takes the catalog's. */
export interface EditorDraftPayload {
  project_id: number;
  process: string;
  content: string;
  files: { path: string; body: string | null }[];
  edits: ConfigEdit[];
  base_sha: string | null;
  would_write: { path: string; origin: string }[];
}

export type ProposalStatus =
  | "pending"
  | "approved"
  | "succeeded"
  | "refused"
  | "declined"
  | "expired";

/** A write the model asked for, held for its conversation's owner (`assistant/proposals.py`). */
export interface ProposalPayload {
  proposal_id: number;
  tool: string;
  title: string;
  preview: Record<string, unknown>;
  status: ProposalStatus;
  expires_at: string;
  decided_by: string | null;
  decided_at: string | null;
  result: Record<string, unknown> | null;
}

/** One argument of a pending proposal its owner may rewrite (`mcp_server/chat/edits.py`). A
 *  `code` field holds the file at `path`. */
export interface EditableField {
  key: string;
  label: string;
  kind: "line" | "text" | "code";
  value: string | null;
  path: string | null;
  nullable: boolean;
  max_length: number | null;
}

export interface EditableProposal {
  proposal_id: number;
  tool: string;
  fields: EditableField[];
}

/** What Approve, Decline and an edit answer (`mcp_server/chat/twins.py::ProposalOut`). */
export interface ProposalDecision {
  proposal_id: number;
  status: ProposalStatus;
  card_item_id: number;
  result: Record<string, unknown> | null;
}

/** `GET /api/orgs/{org}/runtimes/managed`. */
export interface ManagedRuntimeState {
  offered: boolean;
  present: boolean;
}
