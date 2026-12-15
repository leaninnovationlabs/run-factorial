/** A status dot; a live one pulses, and stops under reduced motion (`motion-safe`). */

import { cx } from "./cx";

export function PulseDot({
  tone,
  live = false,
  size = "size-2",
}: {
  tone: string;
  live?: boolean;
  size?: string;
}) {
  return (
    <span
      aria-hidden
      className={cx("shrink-0 rounded-full", size, tone, live && "motion-safe:animate-pulse")}
    />
  );
}
