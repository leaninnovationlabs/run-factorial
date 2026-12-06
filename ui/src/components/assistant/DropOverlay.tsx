/** Covers the assistant while a file is dragged over it. Decoration only: the drop zone it sits in
 *  takes the drop (`useFileDrop`). */

export function DropOverlay() {
  return (
    <div
      data-assistant-drop-overlay
      aria-hidden="true"
      className="absolute inset-0 z-card flex flex-col items-center justify-center gap-1 rounded-md border-2 border-dashed border-selected bg-surface-overlay text-selected text-center transition-colors"
    >
      <span className="pointer-events-none absolute inset-0 rounded-md bg-selected" />
      <p className="pointer-events-none relative text-body font-medium">Drop files to attach</p>
      <p className="pointer-events-none relative text-body-sm text-subtle">
        Images up to 3.75 MB, text files up to 100 KB
      </p>
    </div>
  );
}
