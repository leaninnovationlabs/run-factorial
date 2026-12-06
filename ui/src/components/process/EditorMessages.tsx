import type { ReactNode } from "react";
import { ApiError } from "../../api/client";
import type { ConfigCommitResult, DraftCheck, SelectedFile } from "../../api/types";
import { errorDetails, errorHint, errorText, shortSha } from "../../format";
import { asSentence } from "../activity/words";
import { Code, ErrorDetails, type FlagInput, Lozenge, type MessageAction, ServerText } from "../ui";
import { stubbedManifests } from "./commitGate";

const fileName = (path: string) => path.slice(path.lastIndexOf("/") + 1);
const count = (n: number, noun: string) => `${n} ${noun}${n === 1 ? "" : "s"}`;

/** A row at the top of the validation issues: something the commit has to say that is not a
 *  problem in a file, often with the way to act on it. It is drawn as a problem is, in one row,
 *  so a notice and a problem of one kind look alike. */
export interface Notice {
  key: string;
  appearance: "error" | "warning";
  /** The row's first line, where a problem names its file and line. */
  title?: string;
  body?: ReactNode;
  actions?: MessageAction[];
  /** Announced as it appears: a failure the person's own action caused. */
  isAlert?: boolean;
}

/** Paths, each as code, in a sentence. */
function pathList(paths: string[]): ReactNode {
  return paths.map((path, index) => (
    <span key={path}>
      {index > 0 && ", "}
      <Code>{path}</Code>
    </span>
  ));
}

// A ticket keeps the config it was admitted on (design.md §2 item 8), so a commit never reaches
// one that is already running; the confirmation says so rather than leaving it to be found out.
const RAN = "New tickets run it. Tickets already running keep the version they were admitted on.";
const nothingIn = (branch: string) => `Nothing to commit. The ${branch} branch already holds this`;

/** The commit's notices, a failed request, and what the commit would delete or leave unfinished.
 *  A commit that synced and a draft that checked out are action results, and say so in a flag
 *  (`commitFlag`, `validFlag`) instead. */
export function editorNotices({
  committed,
  sent,
  requestError,
  deleting = [],
  onOpenFile,
  missingAgents = [],
  onCreateAgent,
  draftBase,
  seededSha,
}: {
  committed: ConfigCommitResult | undefined;
  /** The files the commit was asked to carry. */
  sent: SelectedFile[];
  requestError: unknown;
  /** Files staged for deletion: what the next commit removes. */
  deleting?: string[];
  /** Opens a config file by its path; null is the process file. Absent, files are only named. */
  onOpenFile?: (path: string | null) => void;
  /** Agents a step names that the branch, the catalog and the draft all lack. */
  missingAgents?: string[];
  onCreateAgent?: (name: string) => void;
  /** The commit an assistant's draft was written against, and the one this editor started from,
   *  when they differ. */
  draftBase?: string;
  seededSha?: string;
}): Notice[] {
  const notices: Notice[] = [];
  // A no-op commit wrote nothing on purpose, so its empty `written` names no gap.
  const wrote = committed?.committed ? committed : undefined;
  const stubs = wrote ? stubbedManifests(wrote.written, sent) : [];
  const missing = wrote
    ? sent.map((file) => file.path).filter((path) => !wrote.written.includes(path))
    : [];
  if (committed && committed.sync_error !== null) {
    const sha = shortSha(committed.sha);
    notices.push({
      key: "unsynced",
      appearance: "warning",
      isAlert: true,
      title: committed.committed
        ? `Committed ${sha} to ${committed.branch}, but the sync failed`
        : `${nothingIn(committed.branch)}, but the sync of ${sha} failed`,
      body: `${asSentence(committed.sync_error)} Press Back, then press Sync config to try again.`,
      actions: [{ text: "View commit", href: committed.url }],
    });
  }
  // The sync's success is the commit's flag; what stays here is what still needs doing.
  const moved = committed?.sync?.default_process_moved;
  if (moved) {
    notices.push({
      key: "default-moved",
      appearance: "warning",
      title: "The default process moved",
      body: (
        <>
          <Code>{moved.previous}</Code> was removed, so <Code>{moved.now}</Code> is now the default
          process. Use Set as default to change it.
        </>
      ),
    });
  }
  const agentWarnings = committed?.sync?.agent_warnings ?? [];
  if (agentWarnings.length > 0) {
    notices.push({
      key: "agent-warnings",
      appearance: "warning",
      title: "Some agents need attention",
      body: (
        <ul className="list-disc space-y-1 pl-4">
          {agentWarnings.map((warning) => (
            <li key={warning}>{warning}</li>
          ))}
        </ul>
      ),
    });
  }
  if (stubs.length > 0) {
    notices.push({
      key: "stubs",
      appearance: "warning",
      title: "Some agents are unfinished",
      body: (
        <>
          {pathList(stubs)} {stubs.length === 1 ? "has" : "have"} no prompts, so{" "}
          {stubs.length === 1 ? "its" : "their"} <Code>agent.yaml</Code> is comments only. Fill{" "}
          {stubs.length === 1 ? "it" : "them"} in before you activate the project. A step that uses
          an unfinished agent fails when it starts.
        </>
      ),
    });
  }
  if (missing.length > 0) {
    notices.push({
      key: "missing",
      appearance: "error",
      isAlert: true,
      title: "Some edits are missing from the commit",
      body: (
        <>
          {pathList(missing)} {missing.length === 1 ? "was" : "were"} sent but not written. Your
          edit is still here. Commit again.
        </>
      ),
    });
  }
  for (const name of missingAgents) {
    notices.push({
      key: `agent:${name}`,
      appearance: "warning",
      title: `${name} has no files yet`,
      body: "A step names this agent. Without its files the commit writes an empty template, and a step that uses it fails when it starts.",
      actions: onCreateAgent
        ? [{ text: `Create ${name}`, onClick: () => onCreateAgent(name) }]
        : undefined,
    });
  }
  if (deleting.length > 0) {
    notices.push({
      key: "deleting",
      appearance: "warning",
      title: `The next commit deletes ${deleting.length} ${deleting.length === 1 ? "file" : "files"}`,
      body: pathList(deleting),
    });
  }
  if (draftBase && seededSha) {
    notices.push({
      key: "draft-base",
      appearance: "warning",
      title: "The assistant's draft was written against another commit",
      body: (
        <>
          It was drafted from <Code>{shortSha(draftBase)}</Code>, and this editor started from{" "}
          <Code>{shortSha(seededSha)}</Code>. Its process file replaces the whole file, so compare
          it with what the process runs before you press Commit and sync.
        </>
      ),
    });
  }
  if (requestError != null) notices.push(requestNotice(requestError, onOpenFile));
  return notices;
}

/** A request that failed: its reason and hint, the way to the file a refusal names, and the
 *  technical details folded, as `ErrorMessage` gives them. */
function requestNotice(error: unknown, onOpenFile?: (path: string | null) => void): Notice {
  const hint = errorHint(error);
  const details = errorDetails(error);
  const path = error instanceof ApiError ? error.path : null;
  return {
    key: "request",
    appearance: "error",
    isAlert: true,
    body: (
      <>
        <ServerText text={errorText(error)} />
        {hint && (
          <span className="block">
            <ServerText text={hint} />
          </span>
        )}
        {details && <ErrorDetails details={details} />}
      </>
    ),
    actions:
      path && onOpenFile
        ? [{ text: `Open ${fileName(path)}`, onClick: () => onOpenFile(path) }]
        : undefined,
  };
}

const OUTCOME = { created: "Updated", unchanged: "No changes", retired: "Removed" } as const;

/** A commit that synced, as a flag: what it did, lane by lane, and the way to the commit. */
export function commitFlag(committed: ConfigCommitResult | undefined): FlagInput | null {
  if (!committed || committed.sync_error !== null) return null;
  const sha = shortSha(committed.sha);
  return {
    appearance: "success",
    title: committed.committed
      ? `Committed ${sha} to ${committed.branch} and synced`
      : `Synced ${sha}`,
    description: (
      <span className="block space-y-2">
        <span className="block">
          {committed.committed ? RAN : `${nothingIn(committed.branch)}. ${RAN}`}
        </span>
        {committed.sync && committed.sync.results.length > 0 && (
          <span className="flex flex-wrap gap-x-3 gap-y-1">
            {committed.sync.results.map((row) => (
              <span key={row.process} className="inline-flex items-center gap-1.5">
                <Code>{row.process}</Code>
                <Lozenge appearance={row.outcome === "created" ? "success" : "neutral"}>
                  {OUTCOME[row.outcome]}
                </Lozenge>
              </span>
            ))}
          </span>
        )}
      </span>
    ),
    actions: [
      {
        text: "View commit",
        onClick: () => window.open(committed.url, "_blank", "noopener,noreferrer"),
      },
    ],
  };
}

/** A Validate that found nothing, as a flag: what a commit would do. */
export function validFlag(check: DraftCheck | undefined): FlagInput | null {
  if (!check?.valid) return null;
  return {
    appearance: "success",
    title: "The whole config is valid",
    description: `A commit would write ${count(check.would_write.length, "file")} and delete ${check.would_delete.length}.`,
  };
}
