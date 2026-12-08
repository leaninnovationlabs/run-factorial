import { createPortal } from "react-dom";
import type { ReadinessItem } from "../../api/types/config";
import type { ProjectDetail } from "../../api/types/projects";
import { forgeHost } from "../../forge";
import { errorText, shortSha } from "../../format";
import { Code, ConfirmDialog, ErrorMessage, SectionMessage, ServerText, showFlag } from "../ui";
import { AdoptHeadDialog } from "./AdoptHeadDialog";
import { BranchNotice } from "./BranchNotice";
import { ConfigActions } from "./ConfigActions";
import { ConfigGallery } from "./ConfigGallery";
import { ConfigHistory } from "./ConfigHistory";
import { LaneTabs } from "./LaneTabs";
import { NotConnectedNotice } from "./NotConnectedNotice";
import { ProcessEditorBody } from "./ProcessEditorBody";
import { hasPendingEdits } from "./pendingEdits";
import { SyncMessages } from "./SyncMessages";
import { useProcessSection } from "./useProcessSection";

/**
 * The whole process-config section: one tab per lane, each with the graph, agents, skills and MCP
 * servers that lane's config draws, and Edit config and Sync config in the page header above. Edits are held locally, persisted per project so
 * leaving costs nothing, and "Discard edits" puts the editor back the way it opened. Versions
 * themselves are immutable: Commit and sync writes the edits to the `factorial` branch and syncs
 * that commit into the next version — never a version row directly.
 *
 * The section owns the whole `.factorial/` folder, not `process.yaml` alone, so agent health has
 * no readiness row: a checklist row could say "two agents are broken", and the explorer can say
 * which two, on the manifests themselves.
 *
 * The editor is two panes — explorer left, one file right, `process.yaml` selected first — and it
 * replaces the whole page while it is open (`onFullPage`), with its actions on top and Back to
 * return. The config is the longest thing on the page by an order of magnitude, and a drawer over
 * the section or a column beside it was too narrow to read YAML in.
 *
 * The section also owns the `factorial` branch the config lives on (`branch`, its readiness row).
 * Sync always reads that branch. With no branch and nothing synced it is the gallery a lane
 * starts from; otherwise the branch's trouble sits at the top of the lane on show.
 *
 * A reader without `projects:manage` sees every lane as it is drawn, and none of what changes it:
 * no Edit config or Sync config, no Set as default, no gallery, no draft from the assistant. View
 * config opens the editor read-only on the lane's pinned files instead.
 */
export function ProcessSection({
  project,
  branch,
  notConnected = false,
  unreachable,
  onFullPage,
  actionsSlot,
}: {
  project: ProjectDetail;
  branch?: ReadinessItem;
  /** The project has no working GitHub connection: nothing can read the branch, sync or commit,
   *  so the section says that once, with where to fix it, and Edit and Sync wait for it. */
  notConnected?: boolean;
  /** Why a stored connection does not work: GitHub's refusal, said in the notice. */
  unreachable?: ReadinessItem;
  /** Told when the editor opens and closes, so the page can hand it the whole content area. */
  onFullPage?: (on: boolean) => void;
  /** The page header's actions, where Edit config and Sync config go: they act on every lane, so
   *  they sit a level above the lanes. Absent, they lead the section; null, the slot is not
   *  mounted yet. */
  actionsSlot?: HTMLElement | null;
}) {
  const s = useProcessSection({ project, branch, notConnected, unreachable, onFullPage });
  const {
    handoff,
    editing,
    handed,
    lineToOpen,
    editingKey,
    opening,
    fileToOpen,
    canManage,
    closeEditor,
    mode,
    importer,
    permits,
    importChoice,
    forced,
    showGallery,
    processKey,
    editBlocked,
    setEditingKey,
    setEditing,
    history,
    setHistory,
    reviewing,
    setReviewing,
    sync,
    setAdoption,
    fileHandoff,
    fileEditable,
    unsavedElsewhere,
    takeFile,
    replacing,
    takeDraft,
    root,
    review,
    hasLane,
    pendingNew,
    setOpening,
    state,
    adoption,
    syncShown,
    dismissSync,
    adoptionShown,
    dismissAdoption,
    syncError,
  } = s;

  const actions = (
    <ConfigActions
      canManage={canManage}
      sync={sync}
      onReview={review}
      editBlocked={editBlocked}
      notConnected={notConnected}
      hasLane={hasLane}
      pendingNew={pendingNew}
      pendingLane={canManage && processKey !== null && hasPendingEdits(project.id, processKey)}
      onResumeNew={() => {
        setOpening({});
        setEditingKey(null);
        setEditing(true);
      }}
      onEdit={() => {
        setEditingKey(processKey);
        setEditing(true);
      }}
      onHistory={() => setHistory(true)}
    />
  );
  const unpermittedSlugs = permits.variables?.runtime_allowlist?.add ?? [];
  // What is wrong with the branch, and what the last sync said, at the top of the lane on show.
  const notices = (
    <>
      {notConnected ? (
        <NotConnectedNotice project={project} canManage={canManage} unreachable={unreachable} />
      ) : (
        <BranchNotice
          row={state === "checking" ? undefined : branch}
          onCreate={canManage ? () => showGallery("branch-missing") : undefined}
          onReview={review}
          noLanes={processKey === null}
        />
      )}
      <ErrorMessage error={importer.error} className="mx-4 mt-3" />
      {permits.error && (
        <SectionMessage
          appearance="error"
          isAlert
          title={`Imported, but ${unpermittedSlugs.join(", ")} ${
            unpermittedSlugs.length === 1 ? "isn't" : "aren't"
          } permitted for this project`}
          actions={[{ text: "Open Runtime", to: `/projects/${project.id}/configuration/runtime` }]}
          className="mx-4 mt-3"
        >
          <ServerText text={errorText(permits.error)} />{" "}
          {unpermittedSlugs.length === 1
            ? "Permit it under Runtime, in Cloud sandbox runtimes, before its processes can run."
            : "Permit them under Runtime, in Cloud sandbox runtimes, before their processes can run."}
        </SectionMessage>
      )}
      <SyncMessages
        projectId={project.id}
        sync={sync}
        error={syncError}
        headNoticeShown={state === "unknown-head"}
        adoption={adoption ?? undefined}
        synced={{ shown: syncShown !== undefined, dismiss: dismissSync }}
        adopted={{ shown: adoptionShown !== undefined, dismiss: dismissAdoption }}
      />
    </>
  );

  return (
    <div ref={root}>
      <ErrorMessage
        error={handoff.error}
        title="Couldn't open the assistant's draft"
        className="mx-4 mt-3"
      />
      {editing ? (
        // The whole of `<main>`, edge to edge, over the page's padding: `main` is the positioned
        // box that does not scroll with the page, so the two panes get the window's full height
        // to scroll inside.
        <div className="absolute inset-0 z-10 bg-surface">
          <ProcessEditorBody
            key={`${handed?.taken ?? 0}-${lineToOpen.opened}`}
            project={project}
            processKey={editingKey}
            initialText={opening?.text}
            initialTitle={opening?.title}
            initialFile={fileToOpen ?? undefined}
            initialLine={lineToOpen.line ?? undefined}
            initialDraft={handed?.draft}
            readOnly={!canManage}
            heading={{
              title: `${canManage ? "Edit config" : "Config"} · ${editingKey ?? "new process"}`,
              subtitle: canManage ? (
                <span>
                  Nothing is committed to <Code>{project.github_repo}</Code> until you press Commit
                  and sync.
                </span>
              ) : (
                <span>
                  Read-only view of <Code>{project.github_repo}</Code> at the commit this process
                  runs.
                </span>
              ),
              onBack: closeEditor,
            }}
          />
        </div>
      ) : mode ? (
        <>
          {mode === "branch-missing" && project.processes.length > 0 && (
            <SectionMessage appearance="warning" className="mx-4 mt-3">
              This project's processes are not on a factorial branch. The new branch starts empty,
              so they retire at the next sync.
            </SectionMessage>
          )}
          <ConfigGallery
            project={project}
            mode={mode}
            busy={importer.isPending || permits.isPending}
            error={importer.error}
            onImport={importChoice}
            onCancel={forced ? undefined : () => showGallery(null)}
          />
        </>
      ) : (
        <>
          {actionsSlot === undefined ? (
            <div className="flex justify-end border-b border-default p-4">{actions}</div>
          ) : (
            actionsSlot && createPortal(actions, actionsSlot)
          )}
          {processKey === null && (
            <>
              {notices}
              <p className="p-4 text-body text-subtle">
                {notConnected && canManage && hasPendingEdits(project.id, null)
                  ? unreachable
                    ? "No process yet. Your draft is kept for when the GitHub connection works."
                    : "No process yet. Your draft is kept for when GitHub is connected."
                  : !canManage || editBlocked
                    ? "No process yet."
                    : hasPendingEdits(project.id, null)
                      ? "No process yet. Your draft is waiting: press Edit config, then Commit and sync."
                      : "No process yet. Press Edit config to write one, then Commit and sync."}
              </p>
            </>
          )}
          {processKey !== null && (
            <LaneTabs
              project={project}
              processKey={processKey}
              notConnected={notConnected}
              notices={notices}
              s={s}
            />
          )}
        </>
      )}

      {history && <ConfigHistory project={project} onClose={() => setHistory(false)} />}
      {reviewing && (
        <AdoptHeadDialog
          projectId={project.id}
          forge={forgeHost(project.ticket_source, project.settings, project.forge)}
          onClose={() => setReviewing(false)}
          onAdopted={(result) => {
            setReviewing(false);
            sync.reset();
            setAdoption(result);
            const synced = result.sync_error === null;
            showFlag({
              appearance: synced ? "success" : "warning",
              title: `${result.adopted ? "Adopted" : "Already adopted"}${synced ? " and synced" : ", but not synced"}`,
              description: result.adopted
                ? `Recorded your adoption of ${shortSha(result.sha)}.`
                : `${shortSha(result.sha)} was already adopted. Nothing changed.`,
            });
          }}
        />
      )}
      {fileHandoff.file && fileEditable && unsavedElsewhere !== undefined && (
        <ConfirmDialog
          title={`Leave your unsaved edits to ${unsavedElsewhere ?? "the new process"}?`}
          consequence={`The editor opens ${fileHandoff.file} on ${processKey ?? "the new process"}. Your edits stay saved as a draft of their own process.`}
          confirmLabel="Open the file"
          appearance="warning"
          onConfirm={takeFile}
          onCancel={fileHandoff.done}
        />
      )}
      {canManage && handoff.draft && replacing && (
        <ConfirmDialog
          title={`Replace your unsaved edits to ${handoff.lane ?? "the new process"}?`}
          consequence="The assistant's draft takes their place in the editor. Nothing is committed until you press Commit and sync."
          confirmLabel="Replace with the draft"
          appearance="warning"
          onConfirm={takeDraft}
          onCancel={handoff.done}
        />
      )}
    </div>
  );
}
