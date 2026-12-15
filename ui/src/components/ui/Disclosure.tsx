/**
 * The toggle that shows or hides what follows it: a chevron and, unless it is icon-only, words.
 * One look for every fold that is not a panel of its own.
 */

import type { ReactNode } from "react";
import { cx } from "./cx";
import { Icon } from "./icons";
import { Pressable } from "./Pressable";

export function Disclosure({
  open,
  onToggle,
  label,
  controls,
  children,
  className,
}: {
  open: boolean;
  onToggle: () => void;
  /** The accessible name; required when there are no words. */
  label?: string;
  /** The id of the region it shows and hides. */
  controls: string;
  children?: ReactNode;
  className?: string;
}) {
  return (
    <Pressable
      appearance="subtle"
      aria-expanded={open}
      aria-label={label}
      aria-controls={controls}
      onClick={onToggle}
      className={cx("flex min-w-0 items-center gap-1 rounded-sm px-1 text-body-sm", className)}
    >
      <Icon
        glyph={open ? "chevron-down" : "chevron-right"}
        size="small"
        className="shrink-0 text-subtle"
      />
      {children}
    </Pressable>
  );
}
