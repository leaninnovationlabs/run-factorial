/** The assistant's conversations, its sends and stops, and the proposals a person decides. The
 *  conversation itself is followed by `useConversationStream`, not polled.
 *
 *  A write refreshes the list without waiting for it: `mutateAsync` waits on what `onSettled`
 *  returns, and a send must not wait on a slow read of the list. */

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "./client";
import { keys } from "./keys";
import type { ChatAttachmentIn, ChatPointed } from "./types/assistant";

/** Most recent first: the API orders them by their last item. */
export function useConversations() {
  return useQuery({ queryKey: keys.conversations, queryFn: api.listConversations });
}

export function useCreateConversation() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: () => api.createConversation(),
    onSettled: () => void client.invalidateQueries({ queryKey: keys.conversations }),
  });
}

export function useRenameConversation() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: ({ id, title }: { id: number; title: string }) => api.renameConversation(id, title),
    onSettled: () => void client.invalidateQueries({ queryKey: keys.conversations }),
  });
}

export function useDeleteConversation() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (id: number) => api.deleteConversation(id),
    onSettled: () => void client.invalidateQueries({ queryKey: keys.conversations }),
  });
}

/** The send moves the conversation to the top of the list. */
export function useSendMessage() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: ({
      id,
      text,
      page,
      context = [],
      attachments = [],
    }: {
      id: number;
      text: string;
      page: string | null;
      context?: ChatPointed[];
      attachments?: ChatAttachmentIn[];
    }) =>
      // Only when there is some: a message of words alone is the body it always was.
      api.sendAssistantMessage(id, {
        text,
        page,
        ...(context.length > 0 ? { context } : {}),
        ...(attachments.length > 0 ? { attachments } : {}),
      }),
    onSettled: () => void client.invalidateQueries({ queryKey: keys.conversations }),
  });
}

export function useCancelTurn() {
  return useMutation({ mutationFn: (turnId: number) => api.cancelAssistantTurn(turnId) });
}

export function useApproveProposal() {
  return useMutation({ mutationFn: (proposalId: number) => api.approveProposal(proposalId) });
}

export function useDeclineProposal() {
  return useMutation({ mutationFn: (proposalId: number) => api.declineProposal(proposalId) });
}

export function useEditableProposal(proposalId: number) {
  return useQuery({
    queryKey: keys.editableProposal(proposalId),
    queryFn: () => api.getEditableProposal(proposalId),
  });
}

/** The stream redraws the card. The text from before the save is dropped, not refetched: the
 *  editor closes on a save, and a reopened one waits for the stored text instead of showing the
 *  old text while a refetch runs. */
export function useEditProposal() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: ({ id, values }: { id: number; values: Record<string, string | null> }) =>
      api.editProposal(id, values),
    onSuccess: (_, { id }) => client.removeQueries({ queryKey: keys.editableProposal(id) }),
  });
}

export function useAssistantDraft(itemId: number | null) {
  return useQuery({
    queryKey: keys.assistantDraft(itemId ?? 0),
    queryFn: () => api.getAssistantDraft(itemId ?? 0),
    enabled: itemId !== null,
    staleTime: Number.POSITIVE_INFINITY,
  });
}
