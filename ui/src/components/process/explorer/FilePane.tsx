/**
 * The editor's right half for any file but `process.yaml`: one file's body, read or edited, edge
 * to edge under its tab. Its path is the tab's to say; what kind of file it is, and the way back
 * to its original, sit in one thin row over it.
 *
 * `process.yaml` never reaches it: its text belongs to the editor, not to a proposal.
 * `assemble.py` commits it from `yaml_text` and never from the selection. Two kinds of file do:
 *
 * - a proposed file — editable, and its edits are the bundle draft.
 * - a file the branch already has — edited from its own copy while the pin and the head agree on
 *   it (the edit carries the blob it started from), read-only otherwise.
 */

import { useMemo, useState } from "react";
import {
  Button,
  ButtonGroup,
  CodeEditor,
  ConfirmDialog,
  DiffBlock,
  type MarkedLines,
  SectionMessage,
  Spinner,
} from "../../ui";
import { unifiedDiff } from "../../ui/diff";
import { isEmptyManifest } from "./constructs";
import type { ExplorerFile } from "./tree";

export function ConfigFilePane({
  file,
  body,
  loading,
  stale,
  onChange,
  onRevert,
  onConfirm,
  lockReason,
  revertLabel = "Revert to template",
  isNew = false,
  onFillShell,
  deleted = false,
  marked,
  revealLine,
  onRevealed,
  original,
}: {
  file: ExplorerFile;
  body: string;
  /** The body is still being read from the repo. */
  loading?: boolean;
  /** The facts this body was written against have since moved. Reverting clears it; the operator
   *  can also keep the edit as-is with the confirm below. */
  stale: boolean;
  /** Absent makes the pane read-only — a repo file, or the read-only drawer. */
  onChange?: (body: string) => void;
  onRevert?: () => void;
  onConfirm?: () => void;
  /** Why an otherwise editable repo file is read-only here — the pin and the branch head disagree
   *  on it. */
  lockReason?: string;
  revertLabel?: string;
  /** Created in the editor: on no branch and in no proposal yet. */
  isNew?: boolean;
  /** Present when a construct's shell has this path: replaces the body with the shell's and adds
   *  the shell's other files nothing provides yet. */
  onFillShell?: () => void;
  /** Staged for deletion: what went stale is the deletion, not an edit. */
  deleted?: boolean;
  /** The selected problem's lines in this file, and a line to scroll to once (`CodeEditor`). */
  marked?: MarkedLines;
  revealLine?: number;
  onRevealed?: () => void;
  /** What the draft is diffed against for Changes: "" for a file the branch does not have, null
   *  while it is read. Absent offers no toggle. */
  original?: string | null;
}) {
  const proposal = file.proposal;
  const markers = Object.keys(proposal?.facts ?? {});
  const editable = Boolean(onChange);
  const [confirmFill, setConfirmFill] = useState(false);
  // Held per path, so another tab always opens on its editor.
  const [changesOf, setChangesOf] = useState<string | null>(null);
  const changed = typeof original === "string" && !loading && original !== body;
  const showChanges = changed && changesOf === file.path;
  // The line diff is quadratic in the file's length: only the Changes view pays for it.
  const diff = useMemo(
    () => (showChanges ? unifiedDiff(original ?? "", body, file.path) : ""),
    [showChanges, original, body, file.path],
  );
  // Blank or comments only: nothing typed would be lost, so there is nothing to confirm.
  const blank = isEmptyManifest(body);
  const emptyManifest = Boolean(onFillShell) && file.path.endsWith("/agent.yaml") && blank;
  const headerFill = onFillShell && !emptyManifest ? onFillShell : undefined;
  const about = isNew
    ? "New file. The next commit writes it."
    : describe(file, editable, lockReason);
  return (
    <div className="flex h-full min-h-0 flex-col">
      {(about || onRevert || headerFill || changed) && (
        <div className="flex shrink-0 flex-wrap items-center gap-x-3 gap-y-1 border-b border-default px-3 py-1.5 text-body-sm text-subtle">
          <span>{about}</span>
          {(onRevert || headerFill || changed) && (
            <span className="ml-auto flex gap-2">
              {changed && (
                <ChangesToggle
                  showChanges={showChanges}
                  onShow={(on) => setChangesOf(on ? file.path : null)}
                />
              )}
              {headerFill && (
                <Button
                  spacing="compact"
                  onClick={() => (blank ? headerFill() : setConfirmFill(true))}
                >
                  Fill in from the shell
                </Button>
              )}
              {onRevert && (
                <Button spacing="compact" iconBefore="undo" onClick={onRevert}>
                  {revertLabel}
                </Button>
              )}
            </span>
          )}
        </div>
      )}
      {confirmFill && headerFill && (
        <ConfirmDialog
          title="Replace this file with the shell?"
          consequence="The file's current text is replaced. Revert brings it back."
          confirmLabel="Replace the file"
          appearance="warning"
          onConfirm={() => {
            setConfirmFill(false);
            headerFill();
          }}
          onCancel={() => setConfirmFill(false)}
        />
      )}

      {(file.repo?.warning || stale || emptyManifest) && (
        <div className="shrink-0 space-y-2 border-b border-default p-3">
          {(file.repo?.warning || emptyManifest) && (
            <SectionMessage
              appearance="warning"
              actions={
                emptyManifest && onFillShell
                  ? [{ text: "Fill in from the shell", onClick: onFillShell }]
                  : undefined
              }
            >
              {file.repo?.warning ?? "This manifest is empty, so the agent cannot run."}
            </SectionMessage>
          )}
          {stale && (
            <SectionMessage
              appearance="warning"
              title={
                deleted
                  ? "This file changed on the factorial branch since you deleted it"
                  : file.repo
                    ? "This file changed on the factorial branch since you started editing it"
                    : "The config changed since this was edited"
              }
              actions={
                onConfirm
                  ? [
                      {
                        text: deleted
                          ? "Delete it anyway"
                          : file.repo
                            ? "Use my edit anyway"
                            : "Use this version anyway",
                        onClick: onConfirm,
                      },
                    ]
                  : undefined
              }
            >
              {deleted
                ? onConfirm
                  ? undefined
                  : "Sync config, then delete it again or restore it."
                : file.repo
                  ? onConfirm
                    ? undefined
                    : "Sync config, then keep your edit or revert it."
                  : markers.length > 0
                    ? `This file reads ${markers.join(", ")}, and one of those values has moved.`
                    : undefined}
            </SectionMessage>
          )}
        </div>
      )}

      {loading ? (
        <div className="p-4">
          <Spinner />
        </div>
      ) : showChanges ? (
        <DiffBlock
          text={diff}
          label={`Changes to ${file.path}`}
          isCopyable={false}
          className="min-h-0 flex-1 rounded-none [&>pre]:h-full"
        />
      ) : (
        <CodeEditor
          label={file.path}
          file={file.path}
          value={body}
          onChange={onChange}
          readOnly={!editable}
          className="min-h-0 flex-1"
          marked={marked}
          revealLine={revealLine}
          onRevealed={onRevealed}
        />
      )}
    </div>
  );
}

/** Edit or Changes: the editor, or the draft as a read-only diff against its original. */
export function ChangesToggle({
  showChanges,
  onShow,
}: {
  showChanges: boolean;
  onShow: (changes: boolean) => void;
}) {
  return (
    <ButtonGroup label="View">
      <Button spacing="compact" isSelected={!showChanges} onClick={() => onShow(false)}>
        Edit
      </Button>
      <Button spacing="compact" isSelected={showChanges} onClick={() => onShow(true)}>
        Changes
      </Button>
    </ButtonGroup>
  );
}

function describe(file: ExplorerFile, editable: boolean, lockReason?: string): string {
  if (lockReason) return lockReason;
  if (file.repo)
    return editable
      ? "In the repository. Your edit replaces it in the next commit."
      : "In the repository at the commit this version was synced from. Read-only.";
  const proposal = file.proposal;
  if (!proposal) return "";
  return proposal.variant ? `${proposal.component} · ${proposal.variant}` : proposal.component;
}
