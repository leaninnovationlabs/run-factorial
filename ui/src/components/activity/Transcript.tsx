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
 * for. Reasoning keeps its own fold.
 */

import {
  createContext,
  memo,
  useContext,
  useEffect,
  useId,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { ApiError } from "../../api/http";
import { useRunActivity } from "../../api/queries";
import type { ChatItem } from "../../api/types/assistant";
import type { ActivityTurn } from "../../api/types/requests";
import type { StepRun } from "../../api/types/tickets";
import { type ForgeHost, pullHref } from "../../forge";
import { formatRunTime } from "../../format";
import { runShown } from "../../status";
import { useNow } from "../../useNow";
import { AssistantText } from "../assistant/items/AssistantText";
import { ToolGroup } from "../assistant/items/ToolGroup";
import {
  Button,
  cx,
  Disclosure,
  EmptyState,
  ErrorMessage,
  Icon,
  PulseDot,
  SectionMessage,
  Spinner,
  SpinnerGlyph,
  Tag,
  VisuallyHidden,
} from "../ui";
import { atFoot } from "./follow";
import { hasEnded, isRunLive } from "./runs";
import { statusDot } from "./segments";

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

/**
 * The log itself. It shares the run's activity query by key, so nothing else on the page fetches
 * the same run twice.
 *
 * `summary: "folded"` lifts what an ended run said last out of its turns and into a fold named
 * Summary at the head of the log.
 */
export function TranscriptBody({
  run,
  summary,
  repo,
}: {
  run: StepRun;
  summary?: "folded";
  /** The project's repository: only a pull request URL into it becomes a link. */
  repo?: Repo | null;
}) {
  const live = isRunLive(run);
  const activity = useRunActivity(run.id, Boolean(run.runtime_run_id), live);
  const purged = purgedMessage(activity.error);
  const data = activity.data;

  return (
    <div className="flex min-h-0 flex-1 flex-col">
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
        <RepoOf.Provider value={repo ?? null}>
          <Stream turns={data.turns} live={live} run={run} foldSummary={summary === "folded"} />
        </RepoOf.Provider>
      )}
    </div>
  );
}

type Kind = { key: string; verb: string; noun?: [string, string] };

/** A tool's kind of work, by its lowercased name. */
const KINDS: Record<string, Kind> = {};
for (const [names, kind] of [
  [["read", "read_file", "view"], { key: "read", verb: "Read", noun: ["file", "files"] }],
  [
    ["edit", "multiedit", "write", "notebookedit", "apply_patch", "write_file"],
    { key: "edit", verb: "Edited", noun: ["file", "files"] },
  ],
  [
    ["bash", "shell", "exec_command", "local_shell"],
    { key: "run", verb: "Ran", noun: ["command", "commands"] },
  ],
  [["grep", "glob", "ls", "search"], { key: "search", verb: "Searched", noun: ["time", "times"] }],
  [["webfetch", "websearch"], { key: "web", verb: "Fetched", noun: ["page", "pages"] }],
] as [string[], Kind][]) {
  for (const name of names) KINDS[name] = kind;
}

/** `mcp__<server>__<tool>`, the prefix an agent's MCP tools carry (`config/models/mcp.py`). */
const MCP_TOOL = /^mcp__([a-z0-9][a-z0-9-]*)__/i;

function kindOf(tool: string): Kind {
  const server = MCP_TOOL.exec(tool)?.[1];
  if (server) return { key: `mcp:${server}`, verb: `Used ${server}` };
  return KINDS[tool.toLowerCase()] ?? { key: `tool:${tool}`, verb: `Used ${tool}` };
}

type Call = ActivityTurn["tools"][number];

/** A failed call, or a kind with one, reads first. */
const failedFirst =
  <T,>(failed: (item: T) => boolean) =>
  (a: T, b: T) =>
    Number(failed(b)) - Number(failed(a));

/**
 * A run of calls named by the work: "Read 3 files · Ran 2 commands". A kind with a failed call
 * comes first; past three kinds the rest are counted.
 */
function toolSummary(calls: Call[]): string {
  const kinds = new Map<string, Kind & { count: number; failed: boolean }>();
  for (const call of calls) {
    const kind = kindOf(call.tool);
    const seen = kinds.get(kind.key) ?? { ...kind, count: 0, failed: false };
    seen.count += 1;
    seen.failed ||= call.ok === false;
    kinds.set(kind.key, seen);
  }
  const phrases = [...kinds.values()]
    .sort(failedFirst((kind) => kind.failed))
    .map(({ verb, noun, count }) =>
      noun
        ? `${verb} ${count} ${count === 1 ? noun[0] : noun[1]}`
        : count > 1
          ? `${verb} ${count} times`
          : verb,
    );
  const shown = phrases.slice(0, 3).join(" · ");
  return phrases.length > 3 ? `${shown} · +${phrases.length - 3} more` : shown;
}

const PULL = /https:\/\/[^\s)>\]"']+\/(?:pull|merge_requests)\/(\d+)\b/g;
/** A commit only where the text says so: after "commit", or in backticks. Not a colour or a UUID. */
const SHA = /(?:\bcommit\s+|`)([0-9a-f]{7,40})\b/gi;
const PATH = /(?<![\w/:.-])(?:[\w.-]+\/)+[\w.-]+\.[a-z]{1,5}(?![\w/])/g;

type Chip = { text: string; href?: string };

type Repo = { name: string; forge: ForgeHost };

const RepoOf = createContext<Repo | null>(null);

/** The pull requests a text links to. The agent wrote the URL, so only one into the project's
 *  own repository gets an href, and that href is rebuilt from the repository and number. */
function pullsOf(text: string, repo: Repo | null): Chip[] {
  const seen = new Map<string, Chip>();
  const own = repo ? pullHref(repo.name, "", repo.forge) : null;
  for (const [url, number = ""] of text.matchAll(PULL)) {
    const text = `${url.includes("/merge_requests/") ? "MR !" : "PR #"}${number}`;
    const href =
      repo && own && url === `${own}${number}`
        ? pullHref(repo.name, number, repo.forge)
        : undefined;
    if (!seen.has(text)) seen.set(text, href ? { text, href } : { text });
  }
  return [...seen.values()];
}

/** What a reader looks for in what the agent said: its pull requests, commits and files. */
function chipsOf(text: string, repo: Repo | null): Chip[] {
  const chips = pullsOf(text, repo);
  const seen = new Set(chips.map((chip) => chip.text));
  const bare = text.replace(/https?:\/\/\S+/g, " ");
  const add = (text: string) => {
    if (seen.has(text)) return;
    seen.add(text);
    chips.push({ text });
  };
  for (const [, sha = ""] of bare.matchAll(SHA)) {
    if (/\d/.test(sha) && /[a-f]/i.test(sha)) add(sha.slice(0, 12));
  }
  for (const [path] of bare.matchAll(PATH)) add(path);
  return chips;
}

function Chips({ chips }: { chips: Chip[] }) {
  if (chips.length === 0) return null;
  return (
    <ul aria-label="Mentioned" className="flex flex-wrap gap-1">
      {chips.map((chip) => (
        <li key={chip.text}>
          {chip.href ? (
            <Tag href={chip.href} elemBefore={<Icon glyph="link-external" size="small" />}>
              {chip.text}
            </Tag>
          ) : (
            <code className="inline-flex rounded-sm bg-neutral px-1.5 text-body-sm text-subtle">
              {chip.text}
            </code>
          )}
        </li>
      ))}
    </ul>
  );
}

/**
 * Turns' calls as the chat's items, so `ToolGroup` and `ToolLine` draw them unchanged. A call with
 * no result is running only while its run is live; otherwise it never got one, and is stopped.
 */
export function chatCalls(turns: TurnRun, live: boolean): ChatItem[] {
  return turns
    .flatMap((turn) => turn.tools)
    .sort(failedFirst((call: Call) => call.ok === false))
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
        output: call.result,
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
 * The transcript's one scroll area. A live run follows its foot as turns arrive, and scrolling up
 * leaves (`follow.ts`); Jump to latest comes back. A run that ended opens on what it came to, a
 * summary, with the turns folded under it; a live one shows the turns. Each turn is a dot on one
 * line, red where a call failed, and the last takes the run's colour once it ended.
 */
function Stream({
  turns,
  live,
  run,
  foldSummary,
}: {
  turns: ActivityTurn[];
  live: boolean;
  run: StepRun;
  foldSummary: boolean;
}) {
  const scrollRef = useRef<HTMLDivElement>(null);
  const [following, setFollowing] = useState(live);
  // Ticks the Working row's age; a finished run has none.
  useNow(1000, live);
  const ended = !live && hasEnded(run);
  const final = turns.findLast((turn) => turn.text.length > 0)?.text.at(-1) ?? null;
  const closing = foldSummary && ended ? final : null;
  const runs = useMemo(
    () => foldTurns(closing === null ? turns : withoutClosing(turns), live),
    [turns, live, closing],
  );
  const repo = useContext(RepoOf);
  const pulls = useMemo(() => (ended && final ? pullsOf(final, repo) : []), [ended, final, repo]);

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

  const ending = statusDot(runShown(run));
  return (
    <div className="relative flex min-h-0 flex-1 flex-col">
      <div
        ref={scrollRef}
        role="log"
        aria-label="Transcript"
        // biome-ignore lint/a11y/noNoninteractiveTabindex: a scrolling log must be reachable by keyboard
        tabIndex={0}
        className={cx("focus-inset px-3 py-3", "min-h-0 flex-1 overflow-y-auto overscroll-contain")}
      >
        <div className="flex max-w-[70ch] flex-col gap-3 [&_h1]:mt-3 [&_h2]:mt-3 [&_h3]:mt-2 [&_li+li]:mt-1 [&_ol]:my-2 [&_p+p]:mt-2 [&_ul]:my-2">
          {(pulls.length > 0 || closing !== null) && (
            <section aria-label="Run summary" className="flex flex-col gap-2">
              <Chips chips={pulls} />
              {closing !== null && <ClosingSummary text={closing} />}
            </section>
          )}
          <ol className="ml-1 flex flex-col gap-3 border-l border-default">
            {runs.map((turnRun, i) => {
              const failed = turnRun.some((turn) => turn.tools.some((call) => call.ok === false));
              const dot = failed
                ? "bg-chart-danger"
                : ended && i === runs.length - 1
                  ? ending
                  : "bg-chart-neutral";
              return (
                <li key={turnRun[0].index} className="relative flex flex-col gap-2 pl-4">
                  <span data-turn-dot={dot} className="absolute top-1.5 -left-[4.5px] flex">
                    <PulseDot tone={dot} />
                  </span>
                  {failed && <VisuallyHidden>A tool call failed in this turn.</VisuallyHidden>}
                  <Turn run={turnRun} live={live && i === runs.length - 1} />
                </li>
              );
            })}
          </ol>
          {live && foldSummary && (
            <p className="flex items-center gap-2 text-body-sm text-information">
              <SpinnerGlyph size="small" />
              <span className="min-w-0 truncate">{doingNow(turns)}</span>
              {run.started_at && (
                <span aria-live="off" className="shrink-0 tabular-nums">
                  · {formatRunTime(run.started_at, null)}
                </span>
              )}
            </p>
          )}
          {live && !foldSummary && (
            <p className="flex items-center gap-2 text-body-sm text-subtle">
              <PulseDot tone="bg-chart-information" live />
              Working…
              {/* Inside the log, which is polite live: the ticking time must not be read out. */}
              {run.started_at && (
                <span aria-live="off">{` (${formatRunTime(run.started_at, null)})`}</span>
              )}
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

/** `turns` without the last text any of them holds, and without a turn that leaves empty. */
function withoutClosing(turns: ActivityTurn[]): ActivityTurn[] {
  const at = turns.findLastIndex((turn) => turn.text.length > 0);
  const last = turns[at];
  if (!last) return turns;
  const turn: ActivityTurn = { ...last, text: last.text.slice(0, -1) };
  const empty = turn.text.length === 0 && turn.tools.length === 0 && turn.thinking.length === 0;
  return [...turns.slice(0, at), ...(empty ? [] : [turn]), ...turns.slice(at + 1)];
}

/** What the agent said last, folded: a reader who wants the outcome opens it, one who reads the
 *  log is not made to scroll past it. */
function ClosingSummary({ text }: { text: string }) {
  const [open, setOpen] = useState(false);
  const id = useId();
  return (
    <div className="flex min-w-0 flex-col gap-1">
      <Disclosure controls={id} open={open} onToggle={() => setOpen((v) => !v)}>
        <span className="font-medium text-default">Summary</span>
      </Disclosure>
      <div id={id} hidden={!open} className="pl-2">
        {open && <AssistantText text={text} plainLinks />}
      </div>
    </div>
  );
}

/** What a live run is doing, from its latest tool call: "Read src/app.ts", else "Working". */
export function doingNow(turns: ActivityTurn[]): string {
  const call = turns.at(-1)?.tools.at(-1);
  if (!call) return "Working";
  const { verb, noun } = kindOf(call.tool);
  if (call.target) return `${verb} ${call.target}`;
  return noun && noun[0] !== "time" ? `${verb} a ${noun[0]}` : verb;
}

/** Reasoning, quiet: a line of it, and the whole on a press. */
function Reasoning({ thinking }: { thinking: string[] }) {
  const [open, setOpen] = useState(false);
  const id = useId();
  const preview = useMemo(
    () => thinking.join(" ").slice(0, 300).replace(/\s+/g, " ").trim(),
    [thinking],
  );
  return (
    <div className="flex min-w-0 flex-col gap-1">
      <Disclosure controls={id} open={open} onToggle={() => setOpen((v) => !v)}>
        {/* The name starts with the words in sight, so a voice command can say them. */}
        <span className="truncate text-subtlest italic">{preview}</span>
        <VisuallyHidden> (reasoning)</VisuallyHidden>
      </Disclosure>
      <div id={id} hidden={!open} className="contents">
        {open &&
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
    const first = run[0];
    const calls = useMemo(() => chatCalls(run, live), [run, live]);
    const tools = useMemo(() => run.flatMap((turn) => turn.tools), [run]);
    const summary = useMemo(() => toolSummary(tools), [tools]);
    // A live turn's text can still grow; its chips wait until it is done.
    const repo = useContext(RepoOf);
    const chips = useMemo(
      () => (live ? [] : first.text.map((text) => chipsOf(text, repo))),
      [live, first.text, repo],
    );
    const asked = tools.filter((call) => call.question);
    const thinking = useMemo(() => run.flatMap((turn) => turn.thinking), [run]);

    return (
      <>
        {first.text.map((text, i) => (
          // biome-ignore lint/suspicious/noArrayIndexKey: append-only transcript, index is stable
          <div key={i} className="flex flex-col gap-1">
            <AssistantText text={text} plainLinks />
            <Chips chips={chips[i] ?? []} />
          </div>
        ))}
        {calls.length > 0 && (
          <ToolGroup
            calls={calls}
            open={toolsOpen}
            onToggle={() => setToolsOpen((v) => !v)}
            raw
            flush
            summary={summary}
          />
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
        {thinking.length > 0 && <Reasoning thinking={thinking} />}
      </>
    );
  },
  // A re-fold makes new run arrays, so a run compares by its turns.
  (a, b) =>
    a.live === b.live &&
    a.run.length === b.run.length &&
    a.run.every((turn, i) => turn === b.run[i]),
);
