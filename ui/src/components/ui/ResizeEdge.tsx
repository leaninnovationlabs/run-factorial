import {
  type KeyboardEvent,
  type PointerEvent as ReactPointerEvent,
  useRef,
  useState,
} from "react";
import { cx } from "./cx";

const STEP = 16;

/**
 * The border of a column that the reader moves: a window splitter, as ARIA names it, that drags
 * and that the arrow keys move a step at a time; Home and End go to either limit. `side` is the
 * edge of the column it sits on: the left edge of a column at the page's right grows the column
 * as it moves left, the right edge of one at the page's left as it moves right. `top` is a panel's top border: the value is its
 * height, and dragging up or ArrowUp grows it. A double-click or Enter calls `onReset`.
 *
 * `onChange` hears the size asked for, within `min` and `max`: `done` is false while a drag is
 * under way, so the caller can show the size without keeping it, and true for the size to keep.
 */
export function ResizeEdge({
  side,
  value,
  min,
  max,
  onChange,
  onReset,
  label,
}: {
  side: "left" | "right" | "top";
  value: number;
  min: number;
  max: number;
  onChange: (size: number, done: boolean) => void;
  onReset: () => void;
  label: string;
}) {
  const [dragging, setDragging] = useState(false);
  // A ref, not state: pointerup and lostpointercapture arrive together, and the second must see
  // the drag already ended.
  const from = useRef<{ at: number; size: number } | null>(null);
  const grows = side === "right" ? 1 : -1;
  const along = (pointer: ReactPointerEvent) =>
    side === "top" ? pointer.clientY : pointer.clientX;
  const clamp = (size: number) => Math.max(min, Math.min(max, size));
  const at = (pointer: ReactPointerEvent) =>
    from.current ? clamp(from.current.size + grows * (along(pointer) - from.current.at)) : value;

  // Pointer capture keeps the drag's events on the edge wherever the pointer goes, and a
  // cancelled or lost capture ends the drag at the size it reached instead of leaving it held.
  const end = (event: ReactPointerEvent) => {
    if (!from.current) return;
    const width = at(event);
    from.current = null;
    setDragging(false);
    onChange(width, true);
  };

  const step = (event: KeyboardEvent) => {
    const toward = side === "top" ? "ArrowUp" : side === "right" ? "ArrowRight" : "ArrowLeft";
    const away = side === "top" ? "ArrowDown" : side === "right" ? "ArrowLeft" : "ArrowRight";
    if (event.key === "Enter") {
      event.preventDefault();
      onReset();
      return;
    }
    const next =
      event.key === toward
        ? value + STEP
        : event.key === away
          ? value - STEP
          : event.key === "Home"
            ? min
            : event.key === "End"
              ? max
              : null;
    if (next === null) return;
    event.preventDefault();
    onChange(clamp(next), true);
  };

  return (
    // biome-ignore lint/a11y/useSemanticElements: a window splitter, which an <hr> cannot be: it is focusable and has a value
    <div
      role="separator"
      aria-orientation={side === "top" ? "horizontal" : "vertical"}
      aria-label={label}
      aria-valuenow={Math.round(value)}
      aria-valuemin={min}
      aria-valuemax={max}
      tabIndex={0}
      onPointerDown={(event) => {
        if (event.button !== 0) return;
        event.preventDefault();
        event.currentTarget.setPointerCapture?.(event.pointerId);
        from.current = { at: along(event), size: value };
        setDragging(true);
      }}
      onPointerMove={(event) => {
        if (from.current) onChange(at(event), false);
      }}
      onPointerUp={end}
      onPointerCancel={end}
      onLostPointerCapture={end}
      onKeyDown={step}
      onDoubleClick={onReset}
      className={cx(
        "absolute z-card touch-none hover:bg-neutral-hovered focus-visible:bg-neutral-hovered",
        side === "top"
          ? "inset-x-0 -top-0.5 h-1 cursor-row-resize"
          : "inset-y-0 w-1 cursor-ew-resize",
        side === "left" && "-left-0.5",
        side === "right" && "-right-0.5",
        dragging && "bg-neutral-hovered",
      )}
    />
  );
}
