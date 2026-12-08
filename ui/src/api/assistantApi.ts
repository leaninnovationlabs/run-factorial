import { ApiError, call, orgPath, request } from "./http";
import type {
  AssistantReadyOut,
  AssistantSettings,
  AssistantSettingsOut,
  ChatAttachmentIn,
  ChatConversation,
  ChatItems,
  ChatPointed,
  EditableProposal,
  EditorDraftPayload,
  ProposalDecision,
} from "./types/assistant";

export const assistantApi = {
  // --- The assistant: its settings page ----------------------------------------------------------
  //
  // With the cookie, as the MCP routes are: a change records the signed-in person, not the shared
  // token, and the conversation a test makes is theirs.

  getAssistantSettings: () =>
    request<AssistantSettingsOut>(orgPath("/settings/assistant"), { credentials: "include" }),

  getAssistantReady: () =>
    request<AssistantReadyOut>(orgPath("/settings/assistant/ready"), { credentials: "include" }),

  saveAssistantSettings: (body: AssistantSettings) =>
    request<AssistantSettings>(orgPath("/settings/assistant"), {
      method: "PUT",
      body: JSON.stringify(body),
      credentials: "include",
    }),

  /** Refused with `settings_changed` unless the backend and auth mode are the saved ones. */
  setAssistantCredential: (backend: string, authMode: string, value: string) =>
    request<void>(orgPath(`/settings/assistant/credential/${backend}/${authMode}`), {
      method: "PUT",
      body: JSON.stringify({ value }),
      credentials: "include",
    }),

  clearAssistantCredential: (backend: string, authMode: string) =>
    request<void>(orgPath(`/settings/assistant/credential/${backend}/${authMode}`), {
      method: "DELETE",
      credentials: "include",
    }),

  /** One real turn in an archived conversation; a refusal's `detail` is the send path's. */
  testAssistant: () =>
    request<{ conversation_id: number }>(orgPath("/settings/assistant/test"), {
      method: "POST",
      credentials: "include",
    }),

  getAssistantItems: (conversationId: number) =>
    request<ChatItems>(`/api/assistant/conversations/${conversationId}/items`, {
      credentials: "include",
    }),

  // --- The assistant: its conversations, the Drawer's stream, and the proposals it decides ------
  //
  // With the cookie for the same reason: a conversation is its owner's, and every route answers
  // 404 for anyone else's.

  listConversations: () =>
    request<ChatConversation[]>(orgPath("/assistant/conversations"), { credentials: "include" }),

  createConversation: () =>
    request<ChatConversation>(orgPath("/assistant/conversations"), {
      method: "POST",
      body: JSON.stringify({}),
      credentials: "include",
    }),

  renameConversation: (conversationId: number, title: string) =>
    request<ChatConversation>(`/api/assistant/conversations/${conversationId}`, {
      method: "PATCH",
      body: JSON.stringify({ title }),
      credentials: "include",
    }),

  deleteConversation: (conversationId: number) =>
    request<void>(`/api/assistant/conversations/${conversationId}`, {
      method: "DELETE",
      credentials: "include",
    }),

  /** 202 with the queued turn. A refusal's `code` says which: `turn_live`, `not_configured`,
   *  `assistant_unavailable` or `daily_budget`. */
  sendAssistantMessage: (
    conversationId: number,
    body: {
      text: string;
      page: string | null;
      context?: ChatPointed[];
      attachments?: ChatAttachmentIn[];
    },
  ) =>
    request<{ turn_id: number }>(`/api/assistant/conversations/${conversationId}/messages`, {
      method: "POST",
      body: JSON.stringify(body),
      credentials: "include",
    }),

  cancelAssistantTurn: (turnId: number) =>
    request<void>(`/api/assistant/turns/${turnId}/cancel`, {
      method: "POST",
      credentials: "include",
    }),

  /** The conversation's server-sent events, as the body to read. `lastEventId` is the highest
   *  `rev` already held: the API resends every item written or rewritten since. */
  openConversationStream: async (
    conversationId: number,
    lastEventId: number,
    signal: AbortSignal,
  ): Promise<ReadableStream<Uint8Array>> => {
    const response = await call(`/api/assistant/conversations/${conversationId}/stream`, {
      headers: {
        Accept: "text/event-stream",
        ...(lastEventId > 0 ? { "Last-Event-ID": String(lastEventId) } : {}),
      },
      credentials: "include",
      signal,
    });
    if (!response.body) throw new ApiError(response.status, "the stream has no body");
    return response.body;
  },

  approveProposal: (proposalId: number) =>
    request<ProposalDecision>(`/api/assistant/proposals/${proposalId}/approve`, {
      method: "POST",
      credentials: "include",
    }),

  declineProposal: (proposalId: number) =>
    request<ProposalDecision>(`/api/assistant/proposals/${proposalId}/decline`, {
      method: "POST",
      credentials: "include",
    }),

  getEditableProposal: (proposalId: number) =>
    request<EditableProposal>(`/api/assistant/proposals/${proposalId}/editable`, {
      credentials: "include",
    }),

  /** Only the keys the person changed; the server re-checks the whole proposal. */
  editProposal: (proposalId: number, values: Record<string, string | null>) =>
    request<ProposalDecision>(`/api/assistant/proposals/${proposalId}/edit`, {
      method: "POST",
      credentials: "include",
      body: JSON.stringify({ values }),
    }),

  /** An `editor_draft` card's draft, for the process editor to load. */
  getAssistantDraft: (itemId: number) =>
    request<EditorDraftPayload>(`/api/assistant/drafts/${itemId}`, { credentials: "include" }),
};
