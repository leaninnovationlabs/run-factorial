import { Fragment, type ReactNode, useMemo } from "react";
import { Link } from "react-router-dom";
import { useRunActivity } from "../../api/queries";
import type { TrackerDisplay } from "../../api/types/projects";
import type { StepRun, TimelineEntry } from "../../api/types/tickets";
import type { ForgeHost } from "../../forge";
import { formatCost, formatDuration, formatTokens, NO_VALUE } from "../../format";
import { usePersistentState } from "../../storage";
import { useNow } from "../../useNow";
import { EventRow } from "../activity/EventRow";
import { cancelledRetries } from "../activity/retry";
import { isRunLive, type Spawn } from "../activity/runs";
import { EmptyState, SegmentedControl } from "../ui";

type Order = "newest" | "oldest";
const ORDER_KEY = "sf-ui:ticket-audit-order";
const parseOrder = (stored: string | null): Order => (stored === "oldest" ? "oldest" : "newest");

/**
 * A run's audit log: what it used, then every event the orchestrator recorded for the attempt,
 * newest first unless the reader turned it round.
 */
export function WorkspaceAudit({
  run,
  entries,
  timeline,
  spawn,
  repo,
  forge,
  tracker,
}: {
  run: StepRun;
  /** The attempt's events, oldest first (`segmentsFrom`). */
  entries: readonly TimelineEntry[];
  /** The ticket's whole log, which says what overtook a booked retry. */
  timeline: readonly TimelineEntry[];
  spawn: Spawn | undefined;
  repo: string | null | undefined;
  forge: ForgeHost;
  tracker: TrackerDisplay | null;
}) {
  const [order, setOrder] = usePersistentState<Order>(ORDER_KEY, parseOrder, (value) => value);
  const cancelled = useMemo(() => cancelledRetries(timeline), [timeline]);
  const rows = order === "oldest" ? entries : [...entries].reverse();
  const gate = run.kind === "human_gate";
  return (
    <div className="min-h-0 flex-1 overflow-y-auto overscroll-contain">
      <section className="border-b border-default px-5 py-4">
        <h3 className="mb-3 text-body-sm font-semibold text-subtlest uppercase">
          Usage · {gate ? "gate" : `${run.step_name} #${run.attempt}`}
        </h3>
        {gate ? <GateFacts run={run} /> : <RunFacts run={run} spawn={spawn} />}
      </section>
      <section aria-label="Events">
        <div className="flex items-center justify-between gap-3 px-5 pt-3">
          <h3 className="text-body-sm font-semibold text-subtlest uppercase">Events</h3>
          <SegmentedControl
            label="Order"
            spacing="compact"
            value={order}
            onChange={setOrder}
            options={[
              { value: "newest", label: "Newest first" },
              { value: "oldest", label: "Oldest first" },
            ]}
          />
        </div>
        {rows.length > 0 ? (
          <ol className="py-2">
            {rows.map((entry) => (
              <EventRow
                key={entry.id}
                entry={entry}
                repo={repo}
                forge={forge}
                tracker={tracker}
                held={null}
                cancelled={cancelled.get(entry.id)}
                tidy
              />
            ))}
          </ol>
        ) : (
          <EmptyState headingLevel={3} header="No activity recorded for this attempt yet" />
        )}
      </section>
    </div>
  );
}

function RunFacts({ run, spawn }: { run: StepRun; spawn: Spawn | undefined }) {
  const live = isRunLive(run);
  // The transcript's own query, so the count costs no second read of a log already open.
  const activity = useRunActivity(run.id, Boolean(run.runtime_run_id), live);
  const now = useNow(1000, live);
  return (
    <Facts
      facts={[
        ["Agent", spawn?.agent && <span className="font-mono">{spawn.agent}</span>],
        [
          "Runtime",
          spawn?.runtimeSlug && (
            <Link to={`/runtimes/${spawn.runtimeSlug}`} className="font-mono hover:underline">
              {spawn.runtimeSlug}
            </Link>
          ),
        ],
        ["Model", run.model && <span className="font-mono">{run.model}</span>],
        ["Turns", activity.data ? String(activity.data.turns.length) : null],
        ["Duration", elapsed(run.started_at, run.ended_at, now)],
        ["Tokens", formatTokens(run.input_tokens, run.output_tokens)],
        ["Cost", formatCost(run.cost_usd, run.cost_source === "estimated")],
      ]}
    />
  );
}

function GateFacts({ run }: { run: StepRun }) {
  const waiting = run.ended_at === null;
  const now = useNow(30_000, waiting);
  const decided = decidedBy(run);
  return (
    <Facts
      facts={[
        decided ? [decided.term, decided.who] : ["Approver", null],
        ["Waited", elapsed(run.started_at ?? run.created_at, run.ended_at, now)],
      ]}
    />
  );
}

/** Who decided a gate's run, named for what they did. */
export function decidedBy(run: StepRun): { term: string; who: string } | null {
  // A set-aside run keeps the person who decided it; a conflict send-back had no decider.
  if (run.conflict_send_back) return null;
  switch (run.forced_by ? "forced" : run.status) {
    case "approved":
      return run.decided_by ? { term: "Approver", who: run.decided_by } : null;
    case "rejected":
      return run.decided_by ? { term: "Changes requested by", who: run.decided_by } : null;
    case "forced":
      return run.forced_by ? { term: "Forced by", who: run.forced_by } : null;
    default:
      return null;
  }
}

function elapsed(start: string | null, end: string | null, now: number): string | null {
  if (!start) return null;
  const until = end ? new Date(end).getTime() : now;
  return formatDuration((until - new Date(start).getTime()) / 1000);
}

function Facts({ facts }: { facts: [string, ReactNode][] }) {
  return (
    <dl className="grid grid-cols-[repeat(auto-fill,minmax(12rem,1fr))] gap-x-6 gap-y-3 text-body-sm">
      {facts.map(([term, value]) => (
        <Fragment key={term}>
          <div className="min-w-0">
            <dt className="text-subtlest">{term}</dt>
            <dd className="break-words text-default">{value || NO_VALUE}</dd>
          </div>
        </Fragment>
      ))}
    </dl>
  );
}
