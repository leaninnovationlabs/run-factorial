import { formatDay } from "../../format";
import { cx, lookStyle } from "../ui";

/**
 * Done per week, each bar a share of the busiest week. The name says every week's count: a bar
 * says none, and the figure beside it carries only the total.
 *
 * `tile` sits beside a hero figure; `row` beside one in a card or a table row, where it gives
 * way before the figure wraps.
 */
export function DoneSparkline({
  weeks,
  size = "tile",
}: {
  /** Oldest first. The last is the current week, which is not over yet. */
  weeks: readonly { week_start: string; done: number }[];
  size?: "tile" | "row";
}) {
  if (weeks.length < 2) return null;
  const top = Math.max(1, ...weeks.map((week) => week.done));
  return (
    <span
      role="img"
      aria-label={`Done by week: ${weeks.map((week) => `${formatDay(week.week_start)} ${week.done}`).join(", ")}`}
      className={cx(
        "flex items-end gap-px",
        size === "tile" ? "h-6 w-20 self-center" : "h-5 w-12 min-w-6 shrink",
      )}
    >
      {weeks.map((week, index) => (
        <span
          key={week.week_start}
          style={{ height: `${(week.done / top) * 100}%`, ...lookStyle("outcome-done") }}
          className={cx(
            "min-h-0.5 min-w-px flex-1 rounded-xs bg-[var(--look)]",
            index === weeks.length - 1 && "opacity-disabled",
          )}
        />
      ))}
    </span>
  );
}
