import { ApiError } from "../../api/http";
import { useCan } from "../../api/organizationQueries";
import type { useSyncProcessVersions } from "../../api/queries";
import type { ConfigAdoption } from "../../api/types/projects";
import { shortSha } from "../../format";
import { asSentence } from "../activity/words";
import { ErrorMessage, SectionMessage, ServerText } from "../ui";
import { processFilePath, RuntimeSwitch } from "./RuntimeSwitch";
import { SyncResults } from "./SyncResults";

interface Dismissal {
  shown: boolean;
  dismiss: () => void;
}

/** What the last sync, or adoption, had to say. */
export function SyncMessages({
  projectId,
  sync,
  error,
  headNoticeShown,
  adoption,
  synced,
  adopted,
}: {
  projectId: number;
  sync: ReturnType<typeof useSyncProcessVersions>;
  /** The sync's failure while the snapshot it failed on is still the one shown. */
  error: unknown;
  /** The branch notice already says why the head is refused, so that refusal is not said again. */
  headNoticeShown: boolean;
  adoption?: ConfigAdoption;
  /** Whether each success is still open, kept by the section: the editor unmounts this. */
  synced: Dismissal;
  adopted: Dismissal;
}) {
  const canRuntimes = useCan("runtimes:manage");
  const canManage = useCan("projects:manage");
  const refusal = error instanceof ApiError ? error : null;
  const missing = refusal?.code === "runtime_missing" ? refusal.missingRuntimes : null;
  const firstMissing = missing ? Object.keys(missing)[0] : undefined;
  return (
    <div className="space-y-3 border-b border-default p-4 empty:hidden">
      {refusal?.code === "unknown_head" && headNoticeShown ? null : missing && canRuntimes ? (
        <SectionMessage
          appearance="error"
          isAlert
          actions={[
            {
              text: "Add the runtime",
              to: `/runtimes/new${firstMissing ? `?slug=${encodeURIComponent(firstMissing)}` : ""}`,
            },
          ]}
        >
          <ServerText text={refusal?.message ?? ""} />
          {canManage && (
            <div className="mt-3 space-y-3">
              {Object.entries(missing).flatMap(([slug, processKeys]) =>
                processKeys.map((processKey) => (
                  <RuntimeSwitch
                    key={processKey}
                    projectId={projectId}
                    processKey={processKey}
                    path={processFilePath(processKey)}
                    missingSlug={slug}
                    onSwitched={() => sync.mutate(null)}
                  />
                )),
              )}
            </div>
          )}
        </SectionMessage>
      ) : (
        <ErrorMessage error={error} />
      )}
      {sync.data && (
        <SyncResults result={sync.data} shown={synced.shown} onDismiss={synced.dismiss} />
      )}
      {adoption?.sync && (
        <SyncResults
          result={adoption.sync}
          adopted={adoption.adopted}
          shown={adopted.shown}
          onDismiss={adopted.dismiss}
        />
      )}
      {adoption?.sync_error && (
        <SectionMessage
          appearance="warning"
          title={
            adoption.adopted
              ? `Adopted ${shortSha(adoption.sha)}, but couldn't sync it`
              : `${shortSha(adoption.sha)} was already adopted, but the sync failed`
          }
        >
          {asSentence(adoption.sync_error)} Commit a fix on top with Edit config, then press Sync
          config.
        </SectionMessage>
      )}
    </div>
  );
}
