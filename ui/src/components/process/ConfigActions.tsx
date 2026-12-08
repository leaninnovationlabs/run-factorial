import type { useSyncProcessVersions } from "../../api/queries";
import { Button, Code, Lozenge } from "../ui";

/**
 * The page's actions: where the config comes from, and what to do with it — look back through
 * the synced commits and restore one, edit it, or sync the branch it lives on.
 */
export function ConfigActions({
  canManage,
  sync,
  onReview,
  editBlocked,
  notConnected,
  hasLane,
  pendingNew,
  pendingLane,
  onResumeNew,
  onEdit,
  onHistory,
}: {
  /** Without it, View config alone: every other action here writes. */
  canManage: boolean;
  /** The section's, so a sync started from the gallery reports here once the gallery is gone. */
  sync: ReturnType<typeof useSyncProcessVersions>;
  /** Present while the head is a direct push someone can review and adopt. */
  onReview?: () => void;
  /** Why Edit is shut: no working connection, or the branch it would commit to is missing or
   *  refused. */
  editBlocked?: string;
  /** No working GitHub connection: Edit and Sync are shut, and the notice under them says why
   *  once rather than a reason beside each button. */
  notConnected: boolean;
  /** A lane is synced. Without one a project can still sync, because the repo may have one. */
  hasLane: boolean;
  /** A lane not written yet has a draft: the gallery's pick, or work an earlier editor left. */
  pendingNew: boolean;
  /** The lane on show has uncommitted edits. */
  pendingLane: boolean;
  onResumeNew: () => void;
  onEdit: () => void;
  /** Opens the synced commits, and the way back to one. */
  onHistory: () => void;
}) {
  const pending = pendingLane || (!hasLane && pendingNew);
  return (
    <span className="flex flex-wrap items-center justify-end gap-2">
      <span className="text-body-sm text-subtle">
        Config is fetched from the <Code>factorial</Code> branch.
      </span>
      {!canManage && hasLane && (
        <Button disabledReason={notConnected ? editBlocked : undefined} onClick={onEdit}>
          View config
        </Button>
      )}
      {canManage && (
        <>
          {pending && <Lozenge appearance="warning">Unsaved edits</Lozenge>}
          {hasLane && (
            <Button iconBefore="history" onClick={onHistory}>
              History
            </Button>
          )}
          {/* A drafted new lane beside lanes that already run has no tab of its own, so this is the
          only way back to it. */}
          {hasLane && pendingNew && (
            <Button
              disabledReason={notConnected ? undefined : editBlocked}
              isDisabled={notConnected}
              onClick={onResumeNew}
            >
              Edit and finalize new process
            </Button>
          )}
          <Button
            appearance={pending ? "primary" : "default"}
            disabledReason={notConnected ? undefined : editBlocked}
            isDisabled={notConnected}
            onClick={onEdit}
          >
            Edit config
          </Button>
          <Button
            appearance={onReview ? "warning" : pending ? "default" : "primary"}
            isLoading={sync.isPending}
            isDisabled={notConnected && !onReview}
            onClick={() => (onReview ? onReview() : sync.mutate(null))}
          >
            {onReview ? "Review and adopt" : "Sync config"}
          </Button>
        </>
      )}
    </span>
  );
}
