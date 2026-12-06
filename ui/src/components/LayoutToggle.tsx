/**
 * Cards or a list, for a page that can draw either. The choice is the reader's, not the view's,
 * so it is kept in the browser rather than the address: a link someone sends opens in the
 * receiver's own layout. A phone always draws the list and does not offer this.
 */

import { usePersistentState } from "../storage";
import { SegmentedControl } from "./ui";

export type Layout = "cards" | "list";

// Module-level, so the setter `usePersistentState` returns keeps its identity across renders.
const parseLayout = (stored: string | null): Layout => (stored === "list" ? "list" : "cards");
const serializeLayout = (layout: Layout) => layout;

export function useLayout(key: string) {
  return usePersistentState(key, parseLayout, serializeLayout);
}

export function LayoutToggle({
  value,
  onChange,
}: {
  value: Layout;
  onChange: (next: Layout) => void;
}) {
  return (
    <SegmentedControl
      label="Layout"
      value={value}
      onChange={onChange}
      options={[
        { value: "cards", label: "Cards" },
        { value: "list", label: "List" },
      ]}
    />
  );
}
