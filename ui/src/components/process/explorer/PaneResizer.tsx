import { type KeyboardEvent, useState } from "react";
import { cx } from "../../ui";

/** One press of an arrow key. */
const STEP = 16;

/**
 * A panel's border, as the thing that moves it: drag it, or focus it and use the arrow keys (Home
 * and End go to either limit). It reports the size asked for and leaves the limits to the caller,
 * which knows how much room there is.
 *
 * `vertical` is a panel's right border, and the size is its width from `edge`, its left edge.
 * `horizontal` is a panel's top border, and the size is its height up from `edge`, its bottom
 * edge: dragging up makes it taller, as does the up arrow.
 *
 * A window splitter, as ARIA names it: a focusable `separator` that carries the panel's size.
 */
export function PaneResizer({
  size,
  min,
  max,
  edge,
  label,
  orientation = "vertical",
  onResize,
  onDone,
}: {
  size: number;
  min: number;
  max: number;
  /** The panel's fixed edge in the window, read as the pointer moves: its left edge for a
   *  vertical border, its bottom edge for a horizontal one. */
  edge: () => number;
  label: string;
  orientation?: "vertical" | "horizontal";
  onResize: (size: number) => void;
  /** The drag ended, or a key moved it: the size is the one to keep. */
  onDone: () => void;
}) {
  const [dragging, setDragging] = useState(false);
  const vertical = orientation === "vertical";
  const grow = vertical ? "ArrowRight" : "ArrowUp";
  const shrink = vertical ? "ArrowLeft" : "ArrowDown";

  function onKeyDown(event: KeyboardEvent<HTMLDivElement>) {
    const next =
      event.key === grow
        ? size + STEP
        : event.key === shrink
          ? size - STEP
          : event.key === "Home"
            ? min
            : event.key === "End"
              ? max
              : null;
    if (next === null) return;
    event.preventDefault();
    onResize(next);
    onDone();
  }

  return (
    // biome-ignore lint/a11y/useSemanticElements: a window splitter is a focusable separator with a value, which <hr> cannot be
    <div
      role="separator"
      aria-orientation={orientation}
      aria-label={label}
      aria-valuenow={Math.round(size)}
      aria-valuemin={min}
      aria-valuemax={max}
      tabIndex={0}
      onPointerDown={(event) => {
        if (event.button !== 0) return;
        event.preventDefault();
        event.currentTarget.setPointerCapture?.(event.pointerId);
        setDragging(true);
      }}
      onPointerMove={(event) => {
        if (dragging) onResize(vertical ? event.clientX - edge() : edge() - event.clientY);
      }}
      onPointerUp={(event) => {
        if (!dragging) return;
        event.currentTarget.releasePointerCapture?.(event.pointerId);
        setDragging(false);
        onDone();
      }}
      onPointerCancel={() => setDragging(false)}
      onKeyDown={onKeyDown}
      className={cx(
        // The panel's border itself, with a few pixels over the next pane's edge to catch it by.
        vertical
          ? "relative z-10 -mr-1.5 hidden w-1.5 shrink-0 cursor-col-resize touch-none border-l transition-colors md:block"
          : "relative z-10 -mb-1.5 h-1.5 shrink-0 cursor-row-resize touch-none border-t transition-colors",
        dragging ? "border-focused" : "border-default hover:border-bold",
      )}
    />
  );
}
