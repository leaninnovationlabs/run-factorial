import { useId, useState } from "react";
import {
  formatCompactCount,
  formatCost,
  formatDuration,
  formatRelative,
  formatRunTime,
  NO_VALUE,
} from "../../format";
import { ROLE_DOT, ROLE_SUBTLE, ROLE_TEXT, type Role } from "../../status";
import { cx, Disclosure, Icon, Pressable, PulseDot } from "../ui";
import { SpinnerGlyph } from "../ui/SpinnerGlyph";
import {
  ATTEMPT_ROLE,
  type AttemptRow,
  type NextStep,
  type StepBadge,
  type StepGroup,
} from "./stepGroups";

const BADGE_ROLE: Record<StepBadge, Role> = {
  "Needs input": "warning",
  Running: "information",
  Approve: "discovery",
  Blocked: "danger",
  Interrupted: "warning",
  Parked: "warning",
  Paused: "warning",
  Failed: "danger",
};

const TONE_WORDS: Record<AttemptRow["tone"], string> = {
  ok: "succeeded",
  failed: "failed",
  running: "running",
  waiting: "waiting",
  gate: "waiting for an Approve",
  set_aside: "set aside",
};

/** The Steps column: every attempt of every reached step, latest first, then the steps the
 *  pinned config reaches next. */
export function WorkspaceSteps({
  groups,
  next,
  selected,
  onOpen,
}: {
  groups: StepGroup[];
  next: NextStep[];
  selected: { step: string; runId: number } | null;
  onOpen: (step: string, runId: number) => void;
}) {
  const [folded, setFolded] = useState<ReadonlySet<string>>(new Set());
  const toggle = (step: string) =>
    setFolded((was) => {
      const now = new Set(was);
      if (!now.delete(step)) now.add(step);
      return now;
    });

  return (
    <div className="pb-3">
      {groups.map((group, index) => (
        <StepGroupRows
          key={group.step}
          group={group}
          divided={index > 0}
          open={!folded.has(group.step)}
          onToggle={() => toggle(group.step)}
          selected={selected}
          onOpen={onOpen}
        />
      ))}
      {next.length > 0 && (
        <div className="mt-2 border-t border-default px-3 pt-3">
          <h3 className="text-body-sm font-semibold text-subtlest uppercase">Up next</h3>
          <ul className="mt-1.5 space-y-1">
            {next.map((step) => (
              <li key={step.step} className="flex items-center gap-2 text-body-sm text-subtle">
                <span
                  aria-hidden
                  className={cx(
                    "size-2 shrink-0 border border-bold",
                    step.kind === "gate" ? "rotate-45" : "rounded-full",
                  )}
                />
                <span className="truncate font-mono">{step.step}</span>
                <span className="ml-auto text-subtlest">{step.kind}</span>
              </li>
            ))}
          </ul>
        </div>
      )}
    </div>
  );
}

function StepGroupRows({
  group,
  divided,
  open,
  onToggle,
  selected,
  onOpen,
}: {
  group: StepGroup;
  divided: boolean;
  open: boolean;
  onToggle: () => void;
  selected: { step: string; runId: number } | null;
  onOpen: (step: string, runId: number) => void;
}) {
  const regionId = useId();
  const gate = group.kind === "human_gate";
  const isSelected = selected?.step === group.step;
  const latest = group.attempts[0];
  return (
    <section className={cx("py-1", divided && "border-t border-default")}>
      <div className="flex h-8 items-center gap-1 pr-3 pl-1">
        <Disclosure
          open={open}
          onToggle={onToggle}
          controls={regionId}
          label={`Show or hide the attempts of ${group.step}`}
          className="size-6 justify-center px-0"
        />
        <Pressable
          appearance="subtle"
          onClick={() => latest && onOpen(group.step, latest.run.id)}
          className={cx(
            "min-w-0 truncate rounded-sm px-1 font-mono text-body-sm",
            isSelected ? "font-bold" : "font-semibold",
          )}
        >
          {group.step}
        </Pressable>
        <span className="text-body-sm text-subtlest">{gate ? "gate" : formatCost(group.cost)}</span>
        {group.badge && (
          <span
            className={cx(
              "ml-auto shrink-0 rounded-sm px-1.5 text-body-sm font-semibold",
              ROLE_SUBTLE[BADGE_ROLE[group.badge]],
            )}
          >
            {group.badge}
          </span>
        )}
      </div>
      <ul id={regionId} hidden={!open}>
        {group.attempts.map((attempt) => (
          <li key={attempt.run.id}>
            <AttemptButton
              attempt={attempt}
              selected={selected?.runId === attempt.run.id}
              onOpen={() => onOpen(group.step, attempt.run.id)}
            />
          </li>
        ))}
      </ul>
    </section>
  );
}

function AttemptButton({
  attempt,
  selected,
  onOpen,
}: {
  attempt: AttemptRow;
  selected: boolean;
  onOpen: () => void;
}) {
  const { run, tone } = attempt;
  const role = ATTEMPT_ROLE[tone];
  const gate = run.kind === "human_gate";
  const when = run.ended_at ?? run.started_at ?? run.created_at;
  const waiting = tone === "waiting";
  const detail = gate
    ? run.status === "waiting" && run.started_at
      ? `waiting ${formatDuration((Date.now() - new Date(run.started_at).getTime()) / 1000)}`
      : ""
    : `${formatRunTime(run.started_at, run.ended_at)} · ${
        run.input_tokens === null && run.output_tokens === null
          ? NO_VALUE
          : `${formatCompactCount(run.input_tokens ?? 0)} in · ${formatCompactCount(run.output_tokens ?? 0)} out`
      }`;
  return (
    <Pressable
      appearance={waiting ? "warning" : "subtle"}
      isSelected={selected}
      aria-current={selected ? "true" : undefined}
      onClick={onOpen}
      className={cx(
        "block w-full border-l-3 py-2 pr-3 pl-7",
        waiting ? "border-l-warning" : selected ? "border-l-selected" : "border-l-transparent",
      )}
    >
      <span className="flex items-center gap-2 text-body">
        <AttemptIcon tone={tone} />
        <span className="font-medium">{attempt.label}</span>
        <span className="sr-only">{TONE_WORDS[tone]}</span>
        <span className="truncate text-body-sm text-subtle">{formatRelative(when)}</span>
        {!gate && (
          <span className="ml-auto text-body-sm text-subtle tabular-nums">
            {formatCost(run.cost_usd, run.cost_source === "estimated")}
          </span>
        )}
      </span>
      <span className="mt-0.5 block min-h-4 pl-6 text-body-sm text-subtle">{detail}</span>
      {!gate && (
        <span aria-hidden className="mt-1 ml-6 block h-[3px] rounded-full bg-neutral">
          <span
            className={cx("block h-full rounded-full", ROLE_DOT[role])}
            style={{ width: `${attempt.tokenShare * 100}%` }}
          />
        </span>
      )}
    </Pressable>
  );
}

function AttemptIcon({ tone }: { tone: AttemptRow["tone"] }) {
  const box = "flex size-4 shrink-0 items-center justify-center";
  switch (tone) {
    case "running":
      return (
        <span className={cx(box, ROLE_TEXT.information)}>
          <SpinnerGlyph />
        </span>
      );
    case "waiting":
      return (
        <span className={box}>
          <PulseDot tone={ROLE_DOT.warning} live />
        </span>
      );
    case "failed":
      return <Icon glyph="status-error" className="text-icon-danger" />;
    case "ok":
      return <Icon glyph="status-success" className="text-icon-success" />;
    case "gate":
      return (
        <span className={box}>
          <span aria-hidden className={cx("size-2 rotate-45", ROLE_DOT.discovery)} />
        </span>
      );
    default:
      return (
        <span className={box}>
          <PulseDot tone={ROLE_DOT.neutral} />
        </span>
      );
  }
}
