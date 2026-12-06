/**
 * A plain-text code editor: a textarea beside a gutter of line numbers, filling the box it is
 * given. No syntax highlighting and no library — the numbers are the one thing a textarea cannot
 * draw.
 *
 * Lines never wrap, so line N of the text is always row N of the gutter; the gutter follows the
 * textarea's vertical scroll, and its spare bottom padding covers the horizontal scrollbar.
 *
 * `marked` tints a run of lines the way `DiffBlock` tints a diff's rows, from the gutter to the
 * far edge: a layer of rows behind the transparent textarea, scrolled with it as the gutter is.
 * `revealLine` scrolls a line into view once, then `onRevealed` hands the request back, so a
 * remount (another tab and back) does not scroll again.
 */

import { useEffect, useLayoutEffect, useRef } from "react";
import { cx } from "./cx";

export type MarkedLines = { from: number; to: number; tone: "error" | "warning" };

const TINT: Record<MarkedLines["tone"], string> = {
  error: "bg-diff-removed",
  warning: "bg-diff-attention",
};

export function CodeEditor({
  label,
  value,
  onChange,
  readOnly = false,
  placeholder,
  file,
  className,
  marked,
  revealLine,
  onRevealed,
}: {
  /** The textarea's accessible name. */
  label: string;
  /** The file the text is, when it is one: a script that reads a line can then say where it is. */
  file?: string;
  value: string;
  onChange?: (value: string) => void;
  readOnly?: boolean;
  placeholder?: string;
  /** Layout only. */
  className?: string;
  /** Lines to tint, 1-based and inclusive. */
  marked?: MarkedLines;
  /** A line to scroll into view, once. */
  revealLine?: number;
  onRevealed?: () => void;
}) {
  const gutter = useRef<HTMLDivElement>(null);
  const layer = useRef<HTMLDivElement>(null);
  const area = useRef<HTMLTextAreaElement>(null);
  const lines = value.split("\n").length;
  // A marked number's tint reaches across the gutter's padding, to meet the text's.
  const tint = (line: number) =>
    marked && line >= marked.from && line <= marked.to
      ? cx(TINT[marked.tone], "-mr-3 -ml-4 pr-3 pl-4 text-default")
      : undefined;

  function follow(top: number) {
    if (gutter.current) gutter.current.scrollTop = top;
    if (layer.current) layer.current.scrollTop = top;
  }

  // A layer drawn while the text is scrolled starts at the top: put it where the text is.
  // biome-ignore lint/correctness/useExhaustiveDependencies: the marked range is the event
  useLayoutEffect(() => {
    if (layer.current && area.current) layer.current.scrollTop = area.current.scrollTop;
  }, [marked?.from, marked?.to]);

  // biome-ignore lint/correctness/useExhaustiveDependencies: `follow` reads only refs
  useEffect(() => {
    const textarea = area.current;
    if (revealLine === undefined || !textarea) return;
    const row = Number.parseFloat(getComputedStyle(textarea).lineHeight) || 0;
    const top = (revealLine - 1) * row;
    const bottom = top + row;
    const { scrollTop, clientHeight } = textarea;
    if (top < scrollTop || bottom > scrollTop + clientHeight) {
      // A third of the way down, so the lines around it read too.
      textarea.scrollTop = Math.max(0, top - clientHeight / 3);
      follow(textarea.scrollTop);
    }
    onRevealed?.();
  }, [revealLine, onRevealed]);

  return (
    <div
      className={cx(
        "flex min-h-0 bg-surface font-mono text-body-sm leading-relaxed text-default",
        className,
      )}
    >
      <div
        ref={gutter}
        aria-hidden="true"
        className="shrink-0 overflow-hidden border-r border-default bg-surface-sunken py-2 pr-3 pb-8 pl-4 text-right text-subtlest select-none"
      >
        {Array.from({ length: lines }, (_, index) => (
          // biome-ignore lint/suspicious/noArrayIndexKey: a line number is its own identity
          <div key={index} className={tint(index + 1)}>
            {index + 1}
          </div>
        ))}
      </div>
      <div className="relative flex min-w-0 flex-1">
        {marked && (
          <div
            ref={layer}
            data-marked-lines={`${marked.from}-${marked.to}`}
            aria-hidden="true"
            className="pointer-events-none absolute inset-0 overflow-hidden py-2 pb-8"
          >
            {/* As many rows as the text, so the layer scrolls as far as the text does. */}
            <div style={{ height: `${marked.from - 1}lh` }} />
            <div
              className={TINT[marked.tone]}
              style={{ height: `${marked.to - marked.from + 1}lh` }}
            />
            <div style={{ height: `${Math.max(0, lines - marked.to)}lh` }} />
          </div>
        )}
        <textarea
          ref={area}
          data-code-editor
          data-code-file={file}
          aria-label={label}
          value={value}
          onChange={(event) => onChange?.(event.target.value)}
          onScroll={(event) => follow(event.currentTarget.scrollTop)}
          readOnly={readOnly}
          placeholder={placeholder}
          spellCheck={false}
          wrap="off"
          className="focus-inset relative min-w-0 flex-1 resize-none overflow-auto bg-transparent px-3 py-2 whitespace-pre outline-none placeholder:text-subtlest"
        />
      </div>
    </div>
  );
}
