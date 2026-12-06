/**
 * What an agent actually did, drawn the way the assistant's chat draws a reply.
 *
 * It fetches on open rather than with the page: a transcript is large, most runs are never opened,
 * and a finished run's log never changes again — so only a running or idle one keeps polling,
 * every 10 s. The header says when the last answer came and offers Refresh for a reader who will
 * not wait.
 *
 * A turn's text is markdown through `AssistantText`, and its tool calls fold into one `ToolGroup`
 * row, in the chat's reading column (`ItemStream`); a run of turns that only call tools folds into
 * the row before it (`foldTurns`): one look for an agent's work wherever it is
 * read. A tool call carries its name and target only, so `chatCalls` shapes it as a chat call. An
 * `AskUserQuestion`'s question and answer stay outside the fold, as they are what a reader looks
 * for. Reasoning keeps its own fold. The copy text (`transcriptText`) stays a plain log.
 */

import { memo, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { ApiError } from "../../api/client";
import { useRunActivity } from "../../api/queries";
import type { ActivityTurn, ChatItem, StepRun } from "../../api/types";
import { AssistantText } from "../assistant/items/AssistantText";
import { ToolGroup } from "../assistant/items/ToolGroup";
import { Button, EmptyState, ErrorMessage, IconButton, SectionMessage, Spinner } from "../ui";
import { SpinnerGlyph } from "../ui/SpinnerGlyph";
import { atFoot } from "./follow";
import { hasEnded, isLive } from "./runs";

/**
 * Where this run's session lives, phrased for the substrate that ran it.
 *
 * The substrate comes from `agent_spawned`, never `step_run.runtime_kind` — see
 * `runs.ts`'s `spawnsFrom`.
 *
 * The root of a local run is the deployment's `local_root`, which the UI does not know; the run
 * id under the placeholder is enough to find the file, and the file is the transcript of record — the
 * view above is derived from it at read time and nothing is copied to Postgres (decision 34).
 */
export function sessionReference(runtime: string | undefined, runId: string): string | null {
  switch (runtime) {
    case "claude_cli":
      return `<local_root>/runs/${runId}/`;
    case "codex_cli":
      return `<local_root>/runs/${runId}/stdout.jsonl`;
    case "claude_e2b":
    case "codex_e2b":
      // The worker's mirror of the sandbox's stream; `state.json` beside it names the sandbox.
      return `<e2b state_root>/runs/${runId}/stdout.jsonl`;
    default:
      // An unknown or unrecorded substrate gets the id and no claim about where to find it.
      return null;
  }
}

/**
 * A purged run is not a failure to report in red. The step row is kept forever because it is the
 * audit trail; the substrate's copy of the output is not, and is cleaned up with the worktree.
 * Saying so plainly beats an error box that reads like something broke.
 */
function purgedMessage(error: unknown): string | null {
  return error instanceof ApiError && error.status === 410
    ? "This run's transcript was deleted after it finished. Its activity and costs are still on the ticket."
    : null;
}

/** The whole log as plain text, for the copy button: what a reader pastes into an issue. */
export function transcriptText(turns: ActivityTurn[], milestones: string[]): string {
  const lines = milestones.length > 0 ? [`# ${milestones.join(", ")}`] : [];
  for (const turn of turns) {
    for (const text of turn.text) lines.push(`${turn.index} > ${text}`);
    for (const call of turn.tools) {
      const mark = call.ok === false ? "[failed]" : call.ok ? "[ok]" : "[running]";
      lines.push(`${turn.index} ${mark} ${[call.tool, call.target].filter(Boolean).join(" ")}`);
      if (call.question) {
        lines.push(`${turn.index} Q: ${call.question} A: ${call.answer ?? "(no answer)"}`);
      }
    }
  }
  return lines.join("\n");
}

/**
 * The log itself, without the drawer around it (`OutputDrawer`). It shares the drawer's query by
 * key, so the transcript and the drawer's header never fetch the same run twice.
 */
export function TranscriptBody({ run }: { run: StepRun }) {
  const live = isLive(run);
  const activity = useRunActivity(run.id, Boolean(run.runtime_run_id), live);
  const purged = purgedMessage(activity.error);
  const data = activity.data;

  return (
    <div className="flex min-h-0 flex-col">
      {data && (
        <div className="flex items-center justify-end gap-1 px-3 pt-2 text-body-sm text-subtle">
          <UpdatedAgo at={activity.dataUpdatedAt} />
          <IconButton
            icon="refresh"
            label="Refresh the transcript"
            spacing="compact"
            isDisabled={activity.isFetching}
            onClick={() => void activity.refetch()}
          />
        </div>
      )}
      {purged ? (
        <div className="p-4">
          <SectionMessage appearance="information" title="Transcript deleted">
            {purged}
          </SectionMessage>
        </div>
      ) : activity.error && !data ? (
        <div className="p-4">
          <ErrorMessage
            error={activity.error}
            title="Couldn't load this run's output"
            onRetry={() => activity.refetch()}
          />
        </div>
      ) : activity.isPending ? (
        <div className="p-4">
          <Spinner label="Loading the transcript" />
        </div>
      ) : !data?.turns.length ? (
        <div className="p-4">
          <EmptyState
            headingLevel={3}
            header={hasEnded(run) ? "This run recorded no output" : "Nothing captured yet"}
          />
        </div>
      ) : (
        <Stream turns={data.turns} milestones={data.milestones} live={live} />
      )}
    </div>
  );
}

function UpdatedAgo({ at }: { at: number }) {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const timer = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, []);
  const seconds = Math.max(0, Math.round((now - at) / 1000));
  return (
    <span aria-live="off">
      {seconds < 60 ? `updated ${seconds}s ago` : `updated ${Math.floor(seconds / 60)} min ago`}
    </span>
  );
}

/**
 * Turns' calls as the chat's items, so `ToolGroup` and `ToolLine` draw them unchanged. A call with
 * no result is running only while its run is live; otherwise it never got one, and is stopped.
 */
export function chatCalls(turns: TurnRun, live: boolean): ChatItem[] {
  return turns
    .flatMap((turn) => turn.tools)
    .map((call, i) => ({
      id: i,
      turn_id: turns[0].index,
      kind: "tool_call",
      final: call.ok !== null,
      rev: 0,
      payload: {
        name: call.tool,
        input: call.target ? { path: call.target } : {},
        status: call.ok !== null ? "done" : live ? "running" : "stopped",
        ok: call.ok,
        summary: call.ok === false ? call.result : null,
      },
    }));
}

type TurnRun = [ActivityTurn, ...ActivityTurn[]];

const asks = (turn: ActivityTurn) => turn.tools.some((call) => call.question);

const reasonsOnly = (turn: ActivityTurn) =>
  turn.text.length === 0 && turn.tools.length === 0 && turn.thinking.length > 0;

/**
 * Turns read as runs: a turn that only calls tools joins the run before it when nothing that run
 * said or asked comes after its calls, so an agent making one call per turn reads as one fold. A
 * turn that only reasons joins whatever run is open and does not end it; its reasoning shows in
 * that run's fold. A live run's last turn stands alone, as it can still gain text.
 */
export function foldTurns(turns: ActivityTurn[], live = false): TurnRun[] {
  const runs: TurnRun[] = [];
  turns.forEach((turn, i) => {
    const run = runs.at(-1);
    if (!run || (live && i === turns.length - 1)) {
      runs.push([turn]);
      return;
    }
    if (reasonsOnly(turn)) {
      run.push(turn);
      return;
    }
    const last = run.findLast((t) => !reasonsOnly(t));
    const joins = last && last.tools.length > 0 && !asks(last) && last.thinking.length === 0;
    if (joins && turn.text.length === 0 && turn.tools.length > 0) run.push(turn);
    else runs.push([turn]);
  });
  return runs;
}

/**
 * It scrolls inside itself so that a live run can be followed: the stream sits at the foot of a
 * running log and stays there as turns arrive, and scrolling up leaves — see `follow.ts`. A
 * finished run opens at the top instead, because nothing is arriving and the top is where reading
 * starts.
 */
function Stream({
  turns,
  milestones,
  live,
}: {
  turns: ActivityTurn[];
  milestones: string[];
  live: boolean;
}) {
  const scrollRef = useRef<HTMLDivElement>(null);
  const [following, setFollowing] = useState(live);
  const runs = useMemo(() => foldTurns(turns, live), [turns, live]);

  useEffect(() => {
    const element = scrollRef.current;
    if (!element) return;
    const update = () => setFollowing(atFoot(element));
    element.addEventListener("scroll", update, { passive: true });
    return () => element.removeEventListener("scroll", update);
  }, []);

  // Before paint, so an arriving turn is never briefly visible below the fold. `turns` is the
  // trigger, not a value the body reads: a poll may grow the last turn as well as add one.
  // biome-ignore lint/correctness/useExhaustiveDependencies: re-running when the log grows is the intent
  useLayoutEffect(() => {
    const element = scrollRef.current;
    if (element && following) element.scrollTop = element.scrollHeight;
  }, [following, turns]);

  return (
    <div className="relative min-h-0">
      <div
        ref={scrollRef}
        role="log"
        aria-label="Transcript"
        // biome-ignore lint/a11y/noNoninteractiveTabindex: a scrolling log must be reachable by keyboard
        tabIndex={0}
        className="focus-inset max-h-[calc(100dvh-14rem)] overflow-y-auto overscroll-contain px-3 py-4 md:px-5"
      >
        <div className="mx-auto flex max-w-4xl flex-col gap-3">
          {milestones.length > 0 && (
            <p className="text-body-sm text-subtle">{milestones.join(" · ")}</p>
          )}
          {runs.map((run, i) => (
            <Turn key={run[0].index} run={run} live={live && i === runs.length - 1} />
          ))}
          {live && (
            <p className="flex items-center gap-2 text-body-sm text-subtle">
              <SpinnerGlyph size="small" />
              Still running
            </p>
          )}
        </div>
      </div>
      {live && !following && (
        <div className="absolute right-3 bottom-3">
          <Button
            appearance="primary"
            spacing="compact"
            iconAfter="arrow-down"
            onClick={() => setFollowing(true)}
          >
            Jump to latest
          </Button>
        </div>
      )}
    </div>
  );
}

/**
 * A run of turns, in the order it happened: what was said, then what was run, then its reasoning.
 * Only the first turn of a run says anything, and only its last tool turn asks (`foldTurns`).
 */
const Turn = memo(
  function Turn({ run, live }: { run: TurnRun; live: boolean }) {
    const [toolsOpen, setToolsOpen] = useState(false);
    const [showThinking, setShowThinking] = useState(false);
    const first = run[0];
    const calls = useMemo(() => chatCalls(run, live), [run, live]);
    const asked = run.flatMap((turn) => turn.tools).filter((call) => call.question);
    const thinking = run.flatMap((turn) => turn.thinking);

    return (
      <>
        {first.text.map((text, i) => (
          // biome-ignore lint/suspicious/noArrayIndexKey: append-only transcript, index is stable
          <AssistantText key={i} text={text} plainLinks />
        ))}
        {calls.length > 0 && (
          <ToolGroup calls={calls} open={toolsOpen} onToggle={() => setToolsOpen((v) => !v)} raw />
        )}
        {asked.map((call, i) => (
          // biome-ignore lint/suspicious/noArrayIndexKey: append-only transcript, index is stable
          <p key={i} className="whitespace-pre-wrap text-body-sm text-default">
            {call.question} <span className="text-subtlest">Answer:</span>{" "}
            {call.answer ?? (
              <span className="text-subtle italic">
                {call.ok === null ? "No answer yet" : "No answer"}
              </span>
            )}
          </p>
        ))}
        {thinking.length > 0 && (
          <div className="flex flex-col gap-1.5 self-start">
            <Button
              spacing="compact"
              iconBefore={showThinking ? "chevron-down" : "chevron-right"}
              aria-expanded={showThinking}
              onClick={() => setShowThinking((v) => !v)}
            >
              Reasoning ({thinking.length})
            </Button>
            {showThinking &&
              thinking.map((text, i) => (
                <p
                  // biome-ignore lint/suspicious/noArrayIndexKey: append-only transcript, index is stable
                  key={i}
                  className="ml-2 border-l border-default pl-3 whitespace-pre-wrap text-body-sm text-subtle italic"
                >
                  {text}
                </p>
              ))}
          </div>
        )}
      </>
    );
  },
  // A re-fold makes new run arrays, so a run compares by its turns.
  (a, b) =>
    a.live === b.live &&
    a.run.length === b.run.length &&
    a.run.every((turn, i) => turn === b.run[i]),
);
