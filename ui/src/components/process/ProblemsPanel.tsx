/**
 * The foot of the config editor: a bar of one height that counts the problems, and over it, while
 * it is open, a list of one height that scrolls inside. What the checks say never changes either
 * height, so the code above it never moves; only the person does, with Show or Hide or by
 * dragging the list's top border, and that only trims the code's foot.
 *
 * The list holds the commit's notices first (`editorNotices`), then every problem in the draft's
 * files (`editorProblems`). A problem is a row to select: the editor tints its lines, and a press
 * opens its file there. A notice carries its own actions, so it is not a row.
 *
 * The bar's counts are toggles: one shows only that kind, and pressing it again shows all. The
 * counts stay the whole draft's either way. People read it as "Validation issues": the code
 * keeps the word problem.
 */

import { useId, useRef, useState } from "react";
import { safeGet, safeSet } from "../../storage";
import { ActionButton, Button, Code, cx, Icon, Pressable, ServerText } from "../ui";
import type { Notice } from "./EditorMessages";
import { PaneResizer } from "./explorer/PaneResizer";
import { ofTone, type Problem, type ProblemTone } from "./problems";

const HEIGHT_KEY = "sf.problemsHeight";
/** About four rows: the least that still reads as a list. */
export const MIN_LIST_HEIGHT = 96;
export const DEFAULT_LIST_HEIGHT = 176;
/** The most of the window the list may take, so the code always keeps the larger share. */
const MAX_SHARE = 0.6;

/** The list's tallest, for this window. The server renderer has none, so it takes a laptop's. */
function maxListHeight(): number {
  const room = typeof window === "undefined" ? 800 : window.innerHeight;
  return Math.max(MIN_LIST_HEIGHT, Math.floor(room * MAX_SHARE));
}

const clampHeight = (height: number) =>
  Math.round(Math.min(Math.max(height, MIN_LIST_HEIGHT), maxListHeight()));

/** Total: a stored value outlives the app that wrote it. */
function readListHeight(): number {
  const height = Number(safeGet(HEIGHT_KEY) ?? Number.NaN);
  return Number.isFinite(height) && height > 0 ? height : DEFAULT_LIST_HEIGHT;
}

/** One row's frame, a notice's or a problem's, so the two kinds read alike: small text, and a
 *  left border kept for the selection's bar, so selecting a row moves nothing. */
const ROW = "relative flex w-full gap-2 rounded-l-sm rounded-r-md border-l-3 px-3 py-2 text-left";

/** The selected problem's bar: the whole height of its row, in its own role's colour, as a
 *  message's edge is (`messageBox`). The ground alone would not mark a selection. */
const SELECTED_EDGE: Record<ProblemTone, string> = {
  error: "border-l-danger",
  warning: "border-l-warning",
};

const TONE_ICON: Record<ProblemTone, { glyph: "status-error" | "status-warning"; ink: string }> = {
  error: { glyph: "status-error", ink: "text-icon-danger" },
  warning: { glyph: "status-warning", ink: "text-icon-warning" },
};

const plural = (n: number, noun: string) => `${n} ${noun}${n === 1 ? "" : "s"}`;
const fileName = (path: string) => path.slice(path.lastIndexOf("/") + 1);

export function ProblemsPanel({
  problems,
  notices,
  selected,
  onSelect,
  open,
  onToggle,
  checking,
  checked,
  processName,
  filter,
  onFilter,
}: {
  problems: Problem[];
  notices: Notice[];
  /** The key of the row the editor tints. */
  selected: string | null;
  onSelect: (problem: Problem) => void;
  open: boolean;
  onToggle: () => void;
  /** The live check is running; what the list shows is the last result. */
  checking: boolean;
  /** A check has answered, so an empty list means the config has no problems. */
  checked: boolean;
  /** The process file's name, for a problem in it. */
  processName: string;
  /** The one kind shown, or null for every kind. */
  filter: ProblemTone | null;
  /** A count was pressed: show only that kind, or every kind again if it was the one shown. */
  onFilter: (tone: ProblemTone) => void;
}) {
  const listId = useId();
  const list = useRef<HTMLElement>(null);
  // Written when a drag or a key settles it, not on every move, as the explorer's width is.
  const [height, setHeight] = useState(readListHeight);
  const kept = useRef(height);
  const errors =
    problems.filter((p) => p.tone === "error").length +
    notices.filter((n) => n.appearance === "error").length;
  const warnings =
    problems.filter((p) => p.tone === "warning").length +
    notices.filter((n) => n.appearance === "warning").length;
  const rows = ofTone(problems, filter);
  const shownNotices = filter ? notices.filter((n) => n.appearance === filter) : notices;
  return (
    <div className={cx("shrink-0", !open && "border-t border-default")}>
      {open && (
        <PaneResizer
          label="Resize the validation issues"
          orientation="horizontal"
          size={clampHeight(height)}
          min={MIN_LIST_HEIGHT}
          max={maxListHeight()}
          edge={() => list.current?.getBoundingClientRect().bottom ?? 0}
          onResize={(next) => {
            kept.current = clampHeight(next);
            setHeight(kept.current);
          }}
          onDone={() => safeSet(HEIGHT_KEY, String(kept.current))}
        />
      )}
      {open && (
        <section
          ref={list}
          id={listId}
          aria-label="Validation issues"
          // The stored height, kept inside a smaller window than the one it was chosen in.
          style={{ height: clampHeight(height) }}
          className="space-y-1 overflow-y-auto border-b border-default px-4 py-3"
        >
          {shownNotices.map((notice) => (
            <NoticeRow key={notice.key} notice={notice} />
          ))}
          {rows.length > 0 && (
            <ul className="space-y-1">
              {rows.map((problem) => (
                <li key={problem.key}>
                  <ProblemRow
                    problem={problem}
                    fileName={problem.path === null ? processName : fileName(problem.path)}
                    selected={problem.key === selected}
                    onSelect={() => onSelect(problem)}
                  />
                </li>
              ))}
            </ul>
          )}
          {rows.length === 0 && shownNotices.length === 0 && (
            <p className="text-body-sm text-subtle">
              {checking
                ? "Checking the config…"
                : filter === "error"
                  ? "No errors in the config."
                  : filter === "warning"
                    ? "No warnings in the config."
                    : checked
                      ? "No validation issues in the config."
                      : "The process file is checked as you type."}
            </p>
          )}
        </section>
      )}
      <div data-foot-bar className="flex h-10 items-center gap-4 bg-surface-sunken px-4">
        <span className="text-heading-xxs text-subtle">Validation issues</span>
        <fieldset aria-label="Show only" className="flex items-center gap-1">
          <Button
            appearance="ghost"
            spacing="compact"
            isSelected={filter === "error"}
            onClick={() => onFilter("error")}
          >
            <Icon
              glyph="status-error"
              className={errors ? "text-icon-danger" : "text-icon-subtle"}
            />
            {plural(errors, "error")}
          </Button>
          <Button
            appearance="ghost"
            spacing="compact"
            isSelected={filter === "warning"}
            onClick={() => onFilter("warning")}
          >
            <Icon
              glyph="status-warning"
              className={warnings ? "text-icon-warning" : "text-icon-subtle"}
            />
            {plural(warnings, "warning")}
          </Button>
        </fieldset>
        {checking && <span className="text-body-sm text-subtle">Checking…</span>}
        <span className="ml-auto">
          <Button
            spacing="compact"
            iconAfter={open ? "chevron-down" : "arrow-up"}
            aria-expanded={open}
            aria-controls={open ? listId : undefined}
            onClick={onToggle}
          >
            {open ? "Hide validation issues" : "Show validation issues"}
          </Button>
        </span>
      </div>
    </div>
  );
}

function ProblemRow({
  problem,
  fileName,
  selected,
  onSelect,
}: {
  problem: Problem;
  fileName: string;
  selected: boolean;
  onSelect: () => void;
}) {
  const place =
    problem.line === null
      ? problem.where
        ? ` · ${problem.where}`
        : ""
      : problem.endLine !== null && problem.endLine !== problem.line
        ? ` · lines ${problem.line} to ${problem.endLine}`
        : ` · line ${problem.line}`;
  const icon = TONE_ICON[problem.tone];
  return (
    <Pressable
      appearance="subtle"
      isSelected={selected}
      aria-current={selected ? "true" : undefined}
      onClick={onSelect}
      className={cx(ROW, selected ? SELECTED_EDGE[problem.tone] : "border-l-transparent")}
    >
      <Icon glyph={icon.glyph} className={cx("mt-0.5 shrink-0", icon.ink)} />
      <span className="min-w-0 space-y-1 text-body-sm text-default">
        <span className="flex flex-wrap items-center gap-x-2">
          <span className={cx(selected && "font-medium")}>
            {fileName}
            {place}
          </span>
          {problem.code && <Code>{problem.code}</Code>}
        </span>
        <span className="block break-words whitespace-pre-wrap">
          <ServerText text={problem.message} />
        </span>
        {problem.hint && (
          <span className="block text-subtle">
            <ServerText text={problem.hint} />
          </span>
        )}
      </span>
    </Pressable>
  );
}

/** A notice in a problem's row: its title where a problem names its place, then what it says,
 *  then its actions. It is not selected, so its bar stays clear. */
export function NoticeRow({ notice }: { notice: Notice }) {
  const icon = TONE_ICON[notice.appearance];
  return (
    <div role={notice.isAlert ? "alert" : undefined} className={cx(ROW, "border-l-transparent")}>
      <Icon glyph={icon.glyph} className={cx("mt-0.5 shrink-0", icon.ink)} />
      <div className="min-w-0 space-y-1 text-body-sm text-default">
        {notice.title && <p>{notice.title}</p>}
        {notice.body && <div className="break-words whitespace-pre-wrap">{notice.body}</div>}
        {notice.actions && notice.actions.length > 0 && (
          <div className="flex flex-wrap gap-2 pt-1">
            {notice.actions.map((action) => (
              <ActionButton key={action.text} action={action} />
            ))}
          </div>
        )}
      </div>
    </div>
  );
}
