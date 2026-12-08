/**
 * A pending proposal's text, for its owner to rewrite before Approve (`mcp_server/chat/edits.py`),
 * drawn inside its card in place of the preview. The server says which fields there are; Save
 * sends only the ones the person changed, and the server checks the whole proposal again, as its
 * twin did, before anything is written. The fields take no typing while a save is on its way. A
 * refusal says why here, until the person types again, and keeps what was typed. A saved edit is
 * done, and the stream redraws the card with the new diff. Escape is spent here, so the frame
 * around the conversation stays open: it leaves an unchanged editor and does nothing to a changed
 * one, whose typing only Cancel throws away, or to one whose save is on its way. Until the fields
 * load, or when they cannot, the card's heading holds the focus, and Escape there ends editing.
 */

import {
  type KeyboardEvent,
  type ReactNode,
  type RefObject,
  useEffect,
  useRef,
  useState,
} from "react";
import { useEditableProposal, useEditProposal } from "../../../api/queries";
import type { EditableField } from "../../../api/types/assistant";
import { ActionError, Button, CodeEditor, QueryBoundary, TextArea, TextField } from "../../ui";

function FieldControl({
  field,
  value,
  readOnly,
  onChange,
}: {
  field: EditableField;
  value: string;
  readOnly: boolean;
  onChange: (value: string) => void;
}) {
  const maxLength = field.max_length ?? undefined;
  if (field.kind === "code") {
    const name = field.path ?? field.label;
    return (
      <div className="min-w-0 space-y-1">
        <p className="font-mono text-body-sm break-words text-subtle">
          {name.split("/").map((part, index) => (
            // biome-ignore lint/suspicious/noArrayIndexKey: a path's parts, which never move
            <span key={index}>
              {index > 0 && "/"}
              {index > 0 && <wbr />}
              {part}
            </span>
          ))}
        </p>
        <CodeEditor
          label={name}
          file={field.path ?? undefined}
          value={value}
          readOnly={readOnly}
          onChange={onChange}
          className="h-80 min-w-0 overflow-hidden rounded-md border border-input"
        />
      </div>
    );
  }
  if (field.kind === "text") {
    return (
      <TextArea
        label={field.label}
        value={value}
        readOnly={readOnly}
        maxLength={maxLength}
        minimumRows={6}
        onChange={(event) => onChange(event.target.value)}
      />
    );
  }
  return (
    <TextField
      label={field.label}
      value={value}
      readOnly={readOnly}
      maxLength={maxLength}
      onChange={(event) => onChange(event.target.value)}
    />
  );
}

/** Only the keys the person changed; a nullable field they emptied is cleared. */
function changes(fields: EditableField[], draft: Record<string, string>) {
  const values: Record<string, string | null> = {};
  for (const field of fields) {
    const typed = draft[field.key];
    if (typed === undefined || typed === (field.value ?? "")) continue;
    values[field.key] = typed === "" && field.nullable ? null : typed;
  }
  return values;
}

export function ProposalEditForm({
  proposalId,
  heading,
  expiry,
  onDone,
  onSaved,
}: {
  proposalId: number;
  /** The card's heading, outside the form, which holds the focus until there are fields. */
  heading: RefObject<HTMLElement | null>;
  expiry: ReactNode;
  onDone: () => void;
  onSaved: () => void;
}) {
  const editable = useEditableProposal(proposalId);
  const edit = useEditProposal();
  const [draft, setDraft] = useState<Record<string, string>>({});
  const values = changes(editable.data?.fields ?? [], draft);
  const unchanged = Object.keys(values).length === 0;
  const fields = useRef<HTMLDivElement>(null);
  const loaded = editable.data !== undefined;

  useEffect(() => {
    if (loaded) fields.current?.querySelector<HTMLElement>("input, textarea")?.focus();
    else heading.current?.focus();
  }, [loaded, heading]);

  useEffect(() => {
    const title = heading.current;
    if (loaded || !title) return;
    const onEscape = (event: globalThis.KeyboardEvent) => {
      if (event.key !== "Escape" || event.defaultPrevented) return;
      event.preventDefault();
      onDone();
    };
    title.addEventListener("keydown", onEscape);
    return () => title.removeEventListener("keydown", onEscape);
  }, [loaded, heading, onDone]);

  function onKeyDown(event: KeyboardEvent) {
    if (event.key !== "Escape" || event.defaultPrevented) return;
    event.preventDefault();
    if (unchanged && !edit.isPending) onDone();
  }

  return (
    // biome-ignore lint/a11y/noStaticElementInteractions: it takes Escape from the fields inside it
    <div className="min-w-0 space-y-3" onKeyDown={onKeyDown}>
      <QueryBoundary query={editable} errorTitle="Couldn't load the proposal">
        {(data) => (
          <div ref={fields} className="min-w-0 space-y-3">
            {data.fields.map((field) => (
              <FieldControl
                key={field.key}
                field={field}
                value={draft[field.key] ?? field.value ?? ""}
                readOnly={edit.isPending}
                onChange={(value) => {
                  if (edit.isPending) return;
                  // Only a refusal is reset: a reset while the save is on its way drops its onSaved.
                  if (edit.isError) edit.reset();
                  setDraft((was) => ({ ...was, [field.key]: value }));
                }}
              />
            ))}
          </div>
        )}
      </QueryBoundary>
      <ActionError error={edit.error} />
      <div className="flex flex-wrap items-center gap-2">
        {loaded && (
          <Button
            appearance="primary"
            isLoading={edit.isPending}
            aria-disabled={unchanged || undefined}
            onClick={() => edit.mutate({ id: proposalId, values }, { onSuccess: onSaved })}
          >
            Save changes
          </Button>
        )}
        <Button
          aria-disabled={edit.isPending || undefined}
          onClick={() => {
            if (!edit.isPending) onDone();
          }}
        >
          Cancel
        </Button>
        {expiry}
      </div>
    </div>
  );
}
