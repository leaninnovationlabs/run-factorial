/**
 * The assistant docked: the conversation as a column at the page's right edge, which the page
 * narrows for instead of lying under. It is part of the shell's row (`shell/AppShell.tsx`), so it
 * is not an overlay: a drawer or a dialog covers it and makes it inert with the rest of the page.
 *
 * Its width is the reader's, between `DOCK_MIN` and `dockMax`: its left edge is a separator that
 * drags, and that the arrow keys move a step at a time.
 */

import { type ReactNode, type Ref, useEffect, useState } from "react";
import logoUrl from "../../../logo.svg";
import { useLayoutWidths } from "../shell/LayoutWidths";
import { ResizeEdge } from "../ui/ResizeEdge";
import { clampDock, DOCK_DEFAULT, DOCK_MIN, dockMax } from "./frames";

export function DockPanel({
  width,
  onResize,
  actions,
  footer,
  panelRef,
  overlay,
  children,
}: {
  width: number;
  onResize: (width: number) => void;
  actions: ReactNode;
  footer: ReactNode;
  panelRef?: Ref<HTMLElement>;
  /** Drawn over the whole panel, its edge included. */
  overlay?: ReactNode;
  children: ReactNode;
}) {
  const [dragged, setDragged] = useState<number | null>(null);
  const { windowWidth, navWidth, setDockShown } = useLayoutWidths();
  const shown = clampDock(dragged ?? width, windowWidth, navWidth);
  useEffect(() => {
    setDockShown(shown);
    return () => setDockShown(0);
  }, [shown, setDockShown]);

  return (
    <aside
      ref={panelRef}
      data-assistant-dock
      aria-label="Factorial Assistant"
      style={{ width: shown }}
      className="relative flex shrink-0 flex-col border-l border-default bg-surface"
    >
      <ResizeEdge
        side="left"
        value={shown}
        min={DOCK_MIN}
        max={dockMax(windowWidth, navWidth)}
        onChange={(next, done) => {
          setDragged(done ? null : next);
          if (done) onResize(next);
        }}
        onReset={() => onResize(DOCK_DEFAULT)}
        label="The assistant's width"
      />
      <header className="flex h-12 shrink-0 items-center gap-1 border-b border-default pr-2 pl-4">
        <img src={logoUrl} alt="" className="size-5 shrink-0 rounded-xs" />
        <h2 className="min-w-0 flex-1 truncate pl-1 text-heading-xs text-default">Assistant</h2>
        {actions}
      </header>
      <div className="min-h-0 flex-1 overflow-hidden">{children}</div>
      <footer className="border-t border-default px-3 py-3">{footer}</footer>
      {overlay}
    </aside>
  );
}
