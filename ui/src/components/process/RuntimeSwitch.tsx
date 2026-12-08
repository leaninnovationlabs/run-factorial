import { useState } from "react";
import { api } from "../../api/client";
import { useCommitConfig, useRuntimes } from "../../api/queries";
import type { ConfigCommitResult } from "../../api/types/config";
import { Button, Code, ErrorMessage, Select, ServerText } from "../ui";
import { runtimeInText, withRuntimeLine } from "./runtimeLine";
import { runtimeOptions } from "./runtimeOptions";

/** Where a process's file lives on the `factorial` branch. */
export function processFilePath(processKey: string): string {
  return `.factorial/processes/process-${processKey}.yaml`;
}

const UNCHANGED = "The runtime line could not be changed here. Edit it in the config editor.";

/** Points one process that names a missing runtime at one that exists: a commit of its process
 *  file on the `factorial` head with only the `runtime:` line changed. The caller gates it on
 *  `projects:manage` and `runtimes:manage`. The commit syncs itself; its sync error shows here. */
export function RuntimeSwitch({
  projectId,
  processKey,
  path,
  missingSlug,
  onSwitched,
}: {
  projectId: number;
  processKey: string;
  path: string;
  missingSlug: string;
  onSwitched?: (result: ConfigCommitResult) => void;
}) {
  const runtimes = useRuntimes();
  const commit = useCommitConfig(projectId);
  const [pick, setPick] = useState<string | null>(null);
  const [failure, setFailure] = useState<unknown>(null);
  const [busy, setBusy] = useState(false);
  const [syncError, setSyncError] = useState<string | null>(null);
  const offered = runtimeOptions((runtimes.data ?? []).filter((rt) => rt.slug !== missingSlug));
  if (offered.length === 0) return null;

  async function switchRuntime(slug: string) {
    setBusy(true);
    setFailure(null);
    setSyncError(null);
    try {
      const { content, head_sha } = await api.readConfigBranchFile(projectId, path);
      // Only a line this module reads back as the missing slug is rewritten: anything else
      // (a commented-out line, a flow mapping) would turn into a second or broken `runtime:`.
      const next = runtimeInText(content) === missingSlug ? withRuntimeLine(content, slug) : null;
      if (next === null || runtimeInText(next) !== slug) {
        setFailure(new Error(UNCHANGED));
        return;
      }
      // A whole-file rewrite: pinned to the head it was read at, so it cannot revert a later edit.
      const result = await commit.mutateAsync({
        content: next,
        files: [],
        edits: [],
        expectedHead: head_sha ?? undefined,
      });
      setSyncError(result.sync_error);
      onSwitched?.(result);
    } catch (error) {
      setFailure(error);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="space-y-2">
      <div className="flex flex-wrap items-center gap-2">
        <span className="text-body-sm">
          <Code>{processKey}</Code>
        </span>
        <Select
          aria-label={`Runtime for ${processKey}`}
          width="medium"
          value={pick ?? ""}
          disabled={busy}
          onChange={(event) => setPick(event.target.value || null)}
          options={[{ value: "", label: "Pick a runtime", isDisabled: true }, ...offered]}
        />
        <Button
          isDisabled={pick === null}
          isLoading={busy}
          onClick={() => pick && switchRuntime(pick)}
        >
          Switch runtime
        </Button>
      </div>
      <ErrorMessage error={failure} />
      {syncError && (
        <p role="alert" className="text-body-sm text-danger">
          <ServerText text={syncError} />
        </p>
      )}
    </div>
  );
}
