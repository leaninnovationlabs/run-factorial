/**
 * A figure the page leads with: a label, one number, and a caption that gives it its context
 * (`$66.17` · "lifetime · 17 tickets"). `Metric` is the row-level figure; this is the hero one,
 * at `text-metric-lg`, in the house sans with proportional digits — a standalone number is read
 * as a shape, and tabular digits make `121` sit loose at this size.
 *
 * `value` is text already formatted by the caller; nothing is computed here, and no value draws
 * as a dash rather than as a zero, because "nothing yet" and "0" are different claims.
 *
 * `spacing="compact"` is the same label, figure and caption for a tile that sits inside a card:
 * the card is the surface, so the tile has none of its own, and its figure is at a row's size.
 */

import type { ReactNode } from "react";
import { NO_VALUE } from "../../format";
import { cx } from "./cx";
import { Skeleton } from "./states";

export function StatTile({
  label,
  value,
  change,
  caption,
  aside,
  spacing = "default",
  isLoading = false,
}: {
  label: string;
  value: string | null | undefined;
  /** Under the figure: how it moved against an earlier period. */
  change?: ReactNode;
  caption?: ReactNode;
  /** Beside the figure: an estimate's explainer, a sparkline, or nothing. */
  aside?: ReactNode;
  spacing?: "default" | "compact";
  /** The figure is on its way: its place is held, and so is the caption's line, so the tile is
   *  the size it will be. */
  isLoading?: boolean;
}) {
  const compact = spacing === "compact";
  return (
    <div
      data-stat
      className={cx(
        "flex min-w-0 flex-col",
        compact ? "gap-0.5" : "gap-1 rounded-lg border border-default bg-surface px-4 py-3",
      )}
    >
      <span data-stat-label className="text-body-sm text-subtle">
        {label}
      </span>
      <span
        className={compact ? "flex items-center gap-x-2" : "flex flex-wrap items-baseline gap-x-2"}
      >
        {isLoading ? (
          <Skeleton width="4rem" height={compact ? "1.25rem" : "1.75rem"} />
        ) : (
          <>
            <span
              data-stat-value
              className={
                compact
                  ? cx(
                      "shrink-0 whitespace-nowrap text-metric-sm",
                      // In a card of several figures a missing one is quiet, so the eye
                      // lands on the ones that are there.
                      value == null ? "text-subtlest" : "text-default",
                    )
                  : "text-metric-md text-default sm:text-metric-lg"
              }
            >
              {value ?? NO_VALUE}
            </span>
            {aside}
          </>
        )}
      </span>
      {!isLoading && change}
      {caption && (
        <span data-stat-caption className="text-body-sm text-subtlest">
          {isLoading ? " " : caption}
        </span>
      )}
    </div>
  );
}
