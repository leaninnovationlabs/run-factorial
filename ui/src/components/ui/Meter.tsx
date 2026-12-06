/**
 * How much of a limit is used: one bar over a track, read out as `valueText`.
 *
 * The bar never stands alone: the caller writes the same figure as text beside it, and the bar
 * stops at its track while `valueText` says the real figure, which can pass the limit. Not an ADS
 * name: ADS has a progress bar, which is for work that will complete.
 */

import { cx } from "./cx";

export type MeterAppearance = "default" | "warning" | "danger";

const FILL: Record<MeterAppearance, string> = {
  default: "bg-chart-information",
  warning: "bg-chart-warning",
  danger: "bg-chart-danger",
};

export function Meter({
  label,
  value,
  max,
  valueText,
  appearance = "default",
}: {
  /** What is measured; the meter's accessible name. */
  label: string;
  value: number;
  max: number;
  /** The figure in words: "12.8 of 20 hours used". */
  valueText: string;
  appearance?: MeterAppearance;
}) {
  const now = Math.min(Math.max(value, 0), max);
  return (
    // biome-ignore lint/a11y/useSemanticElements: browsers draw <meter> their own way, out of the tokens' reach
    <div
      role="meter"
      aria-label={label}
      aria-valuemin={0}
      aria-valuemax={max}
      aria-valuenow={now}
      aria-valuetext={valueText}
      data-appearance={appearance}
      className="h-2 overflow-hidden rounded-full bg-neutral"
    >
      <div
        className={cx("h-full rounded-full", now > 0 && "min-w-0.5", FILL[appearance])}
        style={{ width: max > 0 ? `${(now / max) * 100}%` : "0%" }}
      />
    </div>
  );
}
