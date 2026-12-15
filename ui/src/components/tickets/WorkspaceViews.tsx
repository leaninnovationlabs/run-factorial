/**
 * A step tab's views of its attempt: the transcript, the terminal and the audit log, and a doc
 * tab's file.
 *
 * The terminal mounts the first time its view is shown and then stays mounted, hidden, behind the
 * other views, so a switch back keeps its connection and writer seat; another attempt drops it
 * unless the terminal is the view in sight, since a hidden one would still connect and take a
 * seat nobody asked for. The transcript mounts afresh, so a live one opens at its
 * foot.
 */

import { type ReactNode, useEffect, useRef, useState } from "react";
import { apiUrl } from "../../api/http";
import { useRunActivity, useRunFileText } from "../../api/queries";
import type { TrackerDisplay } from "../../api/types/projects";
import type { StepRun, TimelineEntry } from "../../api/types/tickets";
import { type ForgeHost, forgeName } from "../../forge";
import { ROLE_DOT } from "../../status";
import { EventRow } from "../activity/EventRow";
import { isRunLive, type Spawn } from "../activity/runs";
import { TranscriptBody } from "../activity/Transcript";
import { AssistantText } from "../assistant/items/AssistantText";
import { TerminalTab } from "../terminal/TerminalTab";
import { Button, CodeBlock, DiffBlock, EmptyState, ErrorMessage, PulseDot, Spinner } from "../ui";
import { WorkspaceAudit } from "./WorkspaceAudit";
import type { View } from "./workspaceTabs";
import { useWorkspaceDoc } from "./workspaceTabs";

/** A served file's frame: no scripts, no same-origin, no forms; the API's CSP says the same, and
 *  either alone keeps an agent-written file inert. Popups only so its links open in a new tab,
 *  where the reader has an address bar (design.md §7.15). */
const FILE_SANDBOX = "allow-popups allow-popups-to-escape-sandbox";

export function WorkspaceViews({
  ticketId,
  run,
  view,
  latest,
  asking,
  awaitsReview,
  entries,
  timeline,
  spawn,
  repo,
  forge,
  tracker,
  approval,
  onSelectRun,
  onAnswer,
}: {
  ticketId: number;
  run: StepRun;
  view: View;
  /** The step's latest attempt. */
  latest: StepRun | null;
  /** The agent asked a question and waits at its prompt (W). */
  asking: boolean;
  /** The step's postconditions call `request_approval()`: the Approval view draws Approve. */
  awaitsReview: boolean;
  /** The attempt's events, oldest first. */
  entries: readonly TimelineEntry[];
  timeline: readonly TimelineEntry[];
  spawn: Spawn | undefined;
  repo: string | null | undefined;
  forge: ForgeHost;
  tracker: TrackerDisplay | null;
  /** The Approval view, drawn by its owner. */
  approval: ReactNode;
  onSelectRun: (runId: number) => void;
  onAnswer: () => void;
}) {
  const agent = run.kind === "agent" && Boolean(run.runtime_run_id);
  const terminalShown = agent && view === "terminal";
  const [terminalSeen, setTerminalSeen] = useState(false);
  const [seenFor, setSeenFor] = useState(run.id);
  if (run.id !== seenFor) {
    setSeenFor(run.id);
    if (!terminalShown) setTerminalSeen(false);
  }
  if (terminalShown && !terminalSeen) setTerminalSeen(true);

  // A run that just ended stops polling: read its turns and outcome once more.
  const runId = run.runtime_run_id;
  const { refetch } = useRunActivity(run.id, Boolean(runId), isRunLive(run));
  const seen = useRef({ id: run.id, status: run.status });
  useEffect(() => {
    const was = seen.current;
    seen.current = { id: run.id, status: run.status };
    if (was.id === run.id && was.status !== run.status && runId) void refetch();
  }, [run.id, run.status, runId, refetch]);

  return (
    <div className="flex min-h-0 flex-1 flex-col">
      {view === "transcript" && (
        <div className="flex min-h-0 flex-1 flex-col">
          {asking && <AskCallout onAnswer={onAnswer} />}
          {runId ? (
            <TranscriptBody
              key={run.id}
              run={run}
              summary="folded"
              repo={repo ? { name: repo, forge } : null}
            />
          ) : (
            <div className="min-h-0 flex-1 overflow-y-auto overscroll-contain">
              <Events entries={entries} repo={repo} forge={forge} tracker={tracker} />
            </div>
          )}
        </div>
      )}
      {agent && terminalSeen && (
        <div hidden={!terminalShown} className="flex min-h-0 flex-1 flex-col">
          <TerminalTab
            key={run.id}
            run={run}
            ticketId={ticketId}
            latest={latest}
            onSelectRun={onSelectRun}
            approve={awaitsReview ? "footer" : null}
          />
        </div>
      )}
      {view === "audit" && (
        <WorkspaceAudit
          run={run}
          entries={entries}
          timeline={timeline}
          spawn={spawn}
          repo={repo}
          forge={forge}
          tracker={tracker}
        />
      )}
      {view === "approval" && approval}
    </div>
  );
}

function AskCallout({ onAnswer }: { onAnswer: () => void }) {
  return (
    <div className="mx-5 mt-4 flex shrink-0 flex-wrap items-center gap-3 rounded-lg border border-dashed border-warning px-4 py-3">
      <PulseDot tone={ROLE_DOT.warning} live />
      <p className="min-w-0 flex-1 text-body text-default">
        The agent asked a question and waits at its prompt.
      </p>
      <Button spacing="compact" onClick={onAnswer}>
        Answer
      </Button>
    </div>
  );
}

function Events({
  entries,
  repo,
  forge,
  tracker,
}: {
  entries: readonly TimelineEntry[];
  repo: string | null | undefined;
  forge: ForgeHost;
  tracker: TrackerDisplay | null;
}) {
  if (entries.length === 0) {
    return <EmptyState headingLevel={3} header="No activity recorded for this attempt yet" />;
  }
  return (
    <ol className="py-2">
      {entries.map((row) => (
        <EventRow
          key={row.id}
          entry={row}
          repo={repo}
          forge={forge}
          tracker={tracker}
          held={null}
        />
      ))}
    </ol>
  );
}

const DIFF = /\.(diff|patch)$/i;

/** A path a doc tab shows formatted first, with a switch to its source. */
export const renderable = (path: string): "html" | "markdown" | null =>
  /\.html?$/i.test(path) ? "html" : /\.md$/i.test(path) ? "markdown" : null;

/**
 * A doc tab's file. A page or markdown is drawn formatted unless `source` is asked for: a page in
 * a frame with no scripts, same-origin or forms (`PageFrame`); markdown
 * through the assistant's renderer, its links shown, not followed, as an agent wrote them. The
 * source, code and a diff are numbered lines, a diff's tinted.
 */
export function DocView({
  runId,
  path,
  source = false,
  forge,
}: {
  runId: number;
  path: string;
  source?: boolean;
  forge: ForgeHost;
}) {
  const doc = useWorkspaceDoc(runId, path);
  const served = doc.entry && !doc.entry.too_large ? doc.pageUrl : null;
  const kind = source ? null : renderable(path);
  // The page itself is framed; only its source needs the text.
  const file = useRunFileText(runId, path, doc.text === null && kind !== "html" ? served : null);
  const text = doc.text ?? file.data ?? null;
  if (kind === "html" && served) {
    return <PageFrame url={served} title={path} />;
  }
  return (
    <div className="min-h-0 flex-1 overflow-auto overscroll-contain p-4">
      {text !== null ? (
        kind === "markdown" ? (
          <div className="max-w-[80ch]">
            <AssistantText text={text} plainLinks />
          </div>
        ) : DIFF.test(path) ? (
          <DiffBlock text={text} label={path} lenient />
        ) : (
          <CodeBlock text={text} label={path} showLineNumbers />
        )
      ) : file.error ? (
        <ErrorMessage error={file.error} title="Couldn't read the file" />
      ) : doc.isPending || file.isFetching ? (
        <Spinner label="Loading the file" />
      ) : (
        <EmptyState
          headingLevel={3}
          header="Factorial does not show this file here"
          description={`Open it on ${forgeName(forge)} from the bar's More menu.`}
        />
      )}
    </div>
  );
}

/** The page in its frame, on the signed link it mounted with: the link changes on the hour, and a
 *  poll must not reload a page someone is reading. */
function PageFrame({ url, title }: { url: string; title: string }) {
  const [src] = useState(() => apiUrl(url));
  return (
    <iframe
      src={src}
      title={title}
      sandbox={FILE_SANDBOX}
      referrerPolicy="no-referrer"
      className="min-h-0 w-full flex-1 border-0"
    />
  );
}
