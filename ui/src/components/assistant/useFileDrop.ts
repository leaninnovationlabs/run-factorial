import { useEffect, useRef, useState } from "react";

export const DROP_ZONE_ATTR = "data-assistant-drop";

const carriesFiles = (event: Event) =>
  (event as DragEvent).dataTransfer?.types.includes("Files") ?? false;

/**
 * True while a drag carrying files, from the system or from the page itself, is over `zone`. A
 * disabled zone still takes the drop, to attach nothing: otherwise the browser would open the file
 * in place of the dashboard.
 * The zone is the element itself, from a callback ref, so one drawn after this hook is still heard.
 */
export function useFileDrop(
  zone: HTMLElement | null,
  options: { enabled: boolean; onFiles: (files: File[]) => void },
): boolean {
  const [isOver, setIsOver] = useState(false);
  const live = useRef(options);
  live.current = options;

  useEffect(() => {
    const element = zone;
    if (!element) return;
    element.setAttribute(DROP_ZONE_ATTR, "");
    let depth = 0;
    let over = false;
    const reset = () => {
      over = false;
      depth = 0;
      setIsOver(false);
    };

    const hover = (event: Event) => {
      if (!carriesFiles(event)) return;
      const { enabled } = live.current;
      event.preventDefault();
      const transfer = (event as DragEvent).dataTransfer;
      if (transfer) transfer.dropEffect = enabled ? "copy" : "none";
      over = enabled;
      setIsOver(enabled);
    };
    const enter = (event: Event) => {
      if (!carriesFiles(event)) return;
      if (!over) depth = 0;
      depth += 1;
      hover(event);
    };
    // Enters and leaves are counted because older WebKit gives a dragleave no relatedTarget, and
    // other browsers fire the enter on the next element before the leave from the last.
    const leave = (event: Event) => {
      const next = (event as DragEvent).relatedTarget as Node | null;
      if (next && !element.contains(next)) reset();
      else if (--depth <= 0) reset();
    };
    // Every drop is delivered here, the overlay's too: the reset unmounts the overlay before a
    // handler of its own could run, since React flushes it between a browser's listeners.
    const drop = (event: Event) => {
      if (!carriesFiles(event)) return;
      event.preventDefault();
      const { enabled, onFiles } = live.current;
      if (enabled) onFiles([...((event as DragEvent).dataTransfer?.files ?? [])]);
      reset();
    };
    const windowLeave = (event: Event) => {
      if ((event as DragEvent).relatedTarget !== null) return;
      if (!element.contains(event.target as Node)) reset();
    };
    element.addEventListener("dragenter", enter);
    element.addEventListener("dragover", hover);
    element.addEventListener("dragleave", leave);
    element.addEventListener("drop", drop);
    window.addEventListener("drop", reset);
    window.addEventListener("dragend", reset);
    window.addEventListener("dragleave", windowLeave);
    return () => {
      element.removeAttribute(DROP_ZONE_ATTR);
      element.removeEventListener("dragenter", enter);
      element.removeEventListener("dragover", hover);
      element.removeEventListener("dragleave", leave);
      element.removeEventListener("drop", drop);
      window.removeEventListener("drop", reset);
      window.removeEventListener("dragend", reset);
      window.removeEventListener("dragleave", windowLeave);
    };
  }, [zone]);

  return isOver;
}

/**
 * A file drop no drop zone took, on a drawer's blanket, the page behind the small window, or a zone
 * that ignored it, goes nowhere, where the browser would otherwise open it in place of the
 * dashboard. It listens on the window as the event bubbles, so a zone's listener has already run.
 */
export function useStrayDropGuard() {
  useEffect(() => {
    const guard = (event: DragEvent) => {
      if (!carriesFiles(event)) return;
      if (event.defaultPrevented) return;
      event.preventDefault();
      if (event.dataTransfer) event.dataTransfer.dropEffect = "none";
    };
    window.addEventListener("dragover", guard);
    window.addEventListener("drop", guard);
    return () => {
      window.removeEventListener("dragover", guard);
      window.removeEventListener("drop", guard);
    };
  }, []);
}
